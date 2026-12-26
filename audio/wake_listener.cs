// Local-only keyword recognition from raw PCM on stdin. No audio is saved.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Speech.Recognition;
using System.Speech.AudioFormat;
using System.Threading;

// SAPI queries stream length/position even for live PCM. Console pipes don't
// implement those properties, so expose a forward-only stream adapter.
//
// The adapter also republishes the incoming bytes as a steady real-time
// stream. The producer may deliver audio in bursts (a pipe buffer draining,
// a batched write), but the recognizer's audio client only keeps running while
// audio arrives at the sample rate. Serving bytes against a wall clock keeps
// the recognizer fed no matter how the producer batches them.
class PcmInput : Stream {
    readonly Stream input;
    readonly int byteRate;
    readonly long leadBytes;
    readonly Queue<byte[]> queue = new Queue<byte[]>();
    readonly object gate = new object();
    // The chunk currently being served and how much of it was already used.
    // A remainder must never go back into the queue: that would reorder the
    // audio and scramble the words the recognizer hears.
    byte[] current;
    int currentPos;
    // producerDone only means "no more bytes will arrive". It must not be
    // confused with "the stream ended": a finished producer can still leave a
    // backlog that has to be paced out.
    bool producerDone;
    long queued;
    long served;
    long position;
    long startMs = -1;
    readonly System.Diagnostics.Stopwatch clock = System.Diagnostics.Stopwatch.StartNew();

    // Opt-in diagnostics (argv "diag"): report what the recognizer asks for.
    public bool Diagnostic;

    public PcmInput(Stream input, int byteRate, long leadBytes) {
        this.input = input;
        this.byteRate = byteRate;
        this.leadBytes = leadBytes;
        Thread pump = new Thread(Pump);
        pump.IsBackground = true;
        pump.Start();
    }

    void Pump() {
        byte[] buffer = new byte[8192];
        long ceiling = (long)(byteRate * 5);  // at most five seconds buffered
        try {
            while (true) {
                lock (gate) {
                    // Back pressure: never buffer more than the ceiling.
                    while (queued > ceiling && !producerDone) Monitor.Wait(gate, 50);
                }
                int read = input.Read(buffer, 0, buffer.Length);
                if (read <= 0) break;
                byte[] copy = new byte[read];
                Buffer.BlockCopy(buffer, 0, copy, 0, read);
                lock (gate) {
                    queue.Enqueue(copy);
                    queued += read;
                    Monitor.PulseAll(gate);
                }
            }
        } catch (Exception) {
            // A closed pipe simply ends the stream.
        }
        lock (gate) {
            producerDone = true;
            Monitor.PulseAll(gate);
        }
    }

    long Allowed() {
        // Pace against the first delivered sample, not against construction
        // time, so a producer that bursted still yields a steady stream.
        long elapsed = clock.ElapsedMilliseconds - startMs;
        if (elapsed < 0) elapsed = 0;
        return elapsed * byteRate / 1000 + leadBytes;
    }

    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return long.MaxValue; } }
    public override long Position {
        get { return position; }
        set { if (value != position) throw new NotSupportedException(); }
    }

    public override int Read(byte[] buffer, int offset, int count) {
        if (count <= 0) return 0;
        System.Diagnostics.Stopwatch watch = null;
        if (Diagnostic) {
            watch = System.Diagnostics.Stopwatch.StartNew();
            Console.Error.WriteLine("READ req=" + count + " start");
            Console.Error.Flush();
        }
        while (true) {
            lock (gate) {
                // Wait for a full request unless the producer really ended.
                while (queued < count && !producerDone) Monitor.Wait(gate, 20);
                if (queued == 0) {
                    if (producerDone) {
                        if (Diagnostic) {
                            Console.Error.WriteLine("READ req=" + count + " EOF ms=" +
                                watch.ElapsedMilliseconds);
                            Console.Error.Flush();
                        }
                        return 0;
                    }
                    continue;
                }
                if (startMs < 0) startMs = clock.ElapsedMilliseconds;
                int take = (int)Math.Min(count, queued);
                // Hold the audio back until the wall clock says it is due. This
                // holds even after the producer finished: a backlog released
                // at once arrives as a burst and the recognizer stops
                // consuming it.
                while (Allowed() - served < take) Monitor.Wait(gate, 10);
                int written = 0;
                while (written < take) {
                    if (current == null || currentPos >= current.Length) {
                        current = queue.Count > 0 ? queue.Dequeue() : null;
                        currentPos = 0;
                        if (current == null) break;
                    }
                    int part = Math.Min(take - written, current.Length - currentPos);
                    Buffer.BlockCopy(current, currentPos, buffer, offset + written, part);
                    written += part;
                    currentPos += part;
                }
                queued -= take;
                served += take;
                position += take;
                if (Diagnostic) {
                    Console.Error.WriteLine("READ req=" + count + " got=" + take +
                        " left=" + queued + " ms=" + watch.ElapsedMilliseconds);
                    Console.Error.Flush();
                }
                return take;
            }
        }
    }

    public override long Seek(long offset, SeekOrigin origin) {
        long target = origin == SeekOrigin.Current ? position + offset : offset;
        if (target != position) throw new NotSupportedException();
        return position;
    }
    public override void Flush() { }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
}

class WakeListener {
    static int Main(string[] args) {
        SpeechRecognitionEngine engine = null;
        ManualResetEvent completed = null;
        try {
            string phrase = args.Length > 0 ? args[0] : "hey hero";
            string language = args.Length > 1 ? args[1] : "en-US";
            int rate = args.Length > 2 ? int.Parse(args[2], CultureInfo.InvariantCulture) : 16000;
            bool diagnostic = args.Length > 3 && args[3] == "diag";
            RecognizerInfo info = null;
            foreach (RecognizerInfo candidate in SpeechRecognitionEngine.InstalledRecognizers()) {
                if (candidate.Culture.Name == language) { info = candidate; break; }
            }
            if (info == null) { Console.WriteLine("ERROR:no_recognizer"); return 2; }
            engine = new SpeechRecognitionEngine(info);
            HashSet<string> phraseSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            if (!string.IsNullOrEmpty(phrase)) {
                foreach (string p in phrase.Split(new char[] { ',', ';' }, StringSplitOptions.RemoveEmptyEntries)) {
                    string t = p.Trim();
                    if (!string.IsNullOrEmpty(t)) phraseSet.Add(t);
                }
            }
            string[] variants = new string[] {
                "hey hero", "ok hero", "okay hero", "hero",
                "hi hero", "he hero", "hello hero", "herro",
                "hey herro", "ok herro", "heero", "hey heero", "ok heero"
            };
            foreach (string v in variants) {
                phraseSet.Add(v);
            }
            Choices choices = new Choices();
            foreach (string p in phraseSet) {
                choices.Add(p);
            }
            GrammarBuilder builder = new GrammarBuilder();
            builder.Culture = info.Culture;
            builder.Append(choices);
            engine.LoadGrammar(new Grammar(builder));
            if (args.Length > 3 && args[3] == "probe") {
                Console.WriteLine("PROBE:ok");
                return 0;
            }
            if (args.Length > 3 && args[3] == "raw") {
                // Transport check: read stdin exactly like the recognizer does,
                // without engaging SAPI. Reports the running byte total.
                byte[] buffer = new byte[1280];
                Stream input = Console.OpenStandardInput();
                long total = 0;
                System.Diagnostics.Stopwatch watch = System.Diagnostics.Stopwatch.StartNew();
                while (watch.Elapsed.TotalSeconds < 12) {
                    int read = input.Read(buffer, 0, buffer.Length);
                    if (read <= 0) { Console.WriteLine("EOF at " + total); break; }
                    total += read;
                    Console.WriteLine("READ " + total);
                    Console.Out.Flush();
                }
                return 0;
            }
            SpeechAudioFormatInfo format = new SpeechAudioFormatInfo(
                rate, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
            // Serve a steady stream. The lead is a short runway so the engine
            // has audio buffered before its first read, not enough to release
            // a burst when the producer delivered everything at once.
            PcmInput pcm = new PcmInput(Console.OpenStandardInput(), rate * 2, rate / 10);
            pcm.Diagnostic = diagnostic;
            engine.SetInputToAudioStream(pcm, format);
            engine.InitialSilenceTimeout = TimeSpan.Zero;
            engine.BabbleTimeout = TimeSpan.Zero;
            completed = new ManualResetEvent(false);
            int exitCode = 0;
            engine.SpeechRecognized += delegate(object sender, SpeechRecognizedEventArgs e) {
                Console.WriteLine("WAKE:" + e.Result.Confidence.ToString("F4", CultureInfo.InvariantCulture));
                Console.Out.Flush();
                if (diagnostic) {
                    Console.Error.WriteLine("RECOGNIZED text=" + e.Result.Text);
                    Console.Error.Flush();
                }
            };
            engine.RecognizeCompleted += delegate(object sender, RecognizeCompletedEventArgs e) {
                if (diagnostic) {
                    Console.Error.WriteLine("COMPLETED error=" + (e.Error == null ? "none" : e.Error.Message) +
                        " cancelled=" + e.Cancelled);
                    Console.Error.Flush();
                }
                if (e.Error != null) {
                    exitCode = 3;
                    Console.WriteLine("ERROR:recognition_failed");
                    Console.Out.Flush();
                }
                completed.Set();
            };
            Console.WriteLine("READY");
            Console.Out.Flush();
            engine.RecognizeAsync(RecognizeMode.Multiple);
            completed.WaitOne();
            return exitCode;
        } catch (Exception) {
            Console.WriteLine("ERROR:helper_failed");
            Console.Out.Flush();
            return 3;
        } finally {
            if (engine != null) engine.Dispose();
            if (completed != null) completed.Dispose();
        }
    }
}
