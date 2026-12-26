// Hero native system helper. Compiled on demand with Windows' own .NET
// Framework compiler (C# 5) -- no extra installs, no network access.
//
//   system-helper.exe radio <bluetooth|wifi> <on|off|toggle|status>
//   system-helper.exe volume <get|set N|up N|down N|mute|unmute|togglemute>
//   system-helper.exe audio_list
//   system-helper.exe audio_default <output|input> <device_id>
//   system-helper.exe bt_list [scan]
//   system-helper.exe bt_conn <connect|disconnect> <name_or_address>
//
// Output is one "key=value" pair per line. Every state change is re-read from
// the OS afterwards, so callers report what actually happened, not what was
// requested.
//
// Exit codes: 0 ok, 2 device not found, 3 access denied, 4 exception,
//             5 usage error, 6 change requested but not applied.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using Windows.Devices.Bluetooth;
using Windows.Devices.Enumeration;
using Windows.Devices.Radios;
using Windows.Foundation;

static class SystemHelper {
    static int Main(string[] args) {
        if (args.Length < 1) return Usage();
        string area = args[0].ToLowerInvariant();
        if (area == "audio_list") {
            try { return AudioListCommand(); }
            catch (Exception ex) { Emit("error", "exception"); Emit("detail", ex.Message); return 4; }
        }
        if (area == "bt_list") {
            try { return BtListCommand(false); }
            catch (Exception ex) { Emit("error", "exception"); Emit("detail", ex.Message); return 4; }
        }
        if (area == "uia_list") {
            try {
                long hw = args.Length > 1 ? long.Parse(args[1]) : 0;
                int lim = args.Length > 2 ? Math.Max(5, Math.Min(120, int.Parse(args[2]))) : 50;
                return UiaListCommand(new IntPtr(hw), lim);
            } catch (Exception ex) { Emit("error", "exception"); Emit("detail", ex.Message); return 4; }
        }
        if (args.Length < 2) return Usage();
        try {
            if (area == "uia_find" && args.Length >= 3) {
                long hw = long.Parse(args[1]);
                return UiaFindCommand(new IntPtr(hw), string.Join(" ", args.Skip(2)));
            }
            if (area == "radio" && args.Length >= 3)
                return RadioCommand(args[1].ToLowerInvariant(), args[2].ToLowerInvariant());
            if (area == "volume")
                return VolumeCommand(args[1].ToLowerInvariant(), args.Length > 2 ? args[2] : null, 0);
            if (area == "mic")
                return VolumeCommand(args[1].ToLowerInvariant(), args.Length > 2 ? args[2] : null, 1);
            if (area == "audio_list")
                return AudioListCommand();
            if (area == "audio_default" && args.Length >= 3)
                return AudioDefaultCommand(args[1].ToLowerInvariant(), args[2]);
            if (area == "bt_list")
                return BtListCommand(args.Length > 1 && args[1].ToLowerInvariant() == "scan");
            if (area == "bt_conn" && args.Length >= 3)
                return BtConnCommand(args[1].ToLowerInvariant(), string.Join(" ", args.Skip(2)));
        } catch (Exception ex) {
            Emit("error", "exception");
            Emit("detail", ex.GetType().Name + ": " + ex.Message.Replace('\r', ' ').Replace('\n', ' '));
            return 4;
        }
        return Usage();
    }

    static int Usage() {
        Emit("error", "usage");
        return 5;
    }

    static void Emit(string key, string value) {
        Console.WriteLine(key + "=" + value);
    }

    // ------------------------------------------------------------- radios
    static int RadioCommand(string kindArg, string op) {
        RadioKind kind;
        if (kindArg == "bluetooth" || kindArg == "bt") kind = RadioKind.Bluetooth;
        else if (kindArg == "wifi" || kindArg == "wi-fi" || kindArg == "wlan") kind = RadioKind.WiFi;
        else { Emit("error", "unknown_radio"); return 5; }
        if (op != "on" && op != "off" && op != "toggle" && op != "status") {
            Emit("error", "unknown_operation");
            return 5;
        }

        Radio radio = FindRadio(kind);
        if (radio == null) {
            // No radio means the adapter is missing, disabled in Device
            // Manager, or its driver is not loaded.
            Emit("error", "not_found");
            return 2;
        }
        RadioState previous = radio.State;
        Emit("name", radio.Name);
        Emit("previous", StateName(previous));
        if (op == "status") {
            Emit("current", StateName(previous));
            return 0;
        }

        RadioState desired;
        if (op == "on") desired = RadioState.On;
        else if (op == "off") desired = RadioState.Off;
        else desired = previous == RadioState.On ? RadioState.Off : RadioState.On;
        Emit("desired", StateName(desired));

        if (previous == desired) {
            Emit("access", "allowed");
            Emit("current", StateName(previous));
            Emit("changed", "false");
            return 0;
        }

        RadioAccessStatus access = Await(radio.SetStateAsync(desired));
        Emit("access", AccessName(access));

        // SetStateAsync can report success before the driver has applied the
        // change, so poll the live state for up to ~5 seconds.
        RadioState now = previous;
        for (int i = 0; i < 34; i++) {
            Radio fresh = FindRadio(kind);
            now = fresh != null ? fresh.State : RadioState.Unknown;
            if (now == desired) break;
            if (access != RadioAccessStatus.Allowed && i >= 2) break;
            Thread.Sleep(150);
        }
        Emit("current", StateName(now));
        Emit("changed", now != previous ? "true" : "false");
        if (now == desired) return 0;
        return access == RadioAccessStatus.Allowed ? 6 : 3;
    }

    static Radio FindRadio(RadioKind kind) {
        IReadOnlyList<Radio> radios = Await(Radio.GetRadiosAsync());
        return radios.FirstOrDefault(r => r.Kind == kind);
    }

    static string StateName(RadioState state) {
        return state.ToString().ToLowerInvariant();
    }

    static string AccessName(RadioAccessStatus status) {
        switch (status) {
            case RadioAccessStatus.Allowed: return "allowed";
            case RadioAccessStatus.DeniedByUser: return "denied_by_user";
            case RadioAccessStatus.DeniedBySystem: return "denied_by_system";
            default: return "unspecified";
        }
    }

    static T Await<T>(IAsyncOperation<T> op) {
        DateTime deadline = DateTime.UtcNow.AddSeconds(15);
        while (op.Status == AsyncStatus.Started) {
            if (DateTime.UtcNow > deadline) throw new TimeoutException("Windows did not answer in time.");
            Thread.Sleep(10);
        }
        if (op.Status == AsyncStatus.Error) throw op.ErrorCode;
        if (op.Status == AsyncStatus.Canceled) throw new OperationCanceledException();
        return op.GetResults();
    }

    // ------------------------------------------------------------- volume & mic
    static int VolumeCommand(string op, string amountArg, int flow) {
        IAudioEndpointVolume endpoint = DefaultEndpoint(flow);
        if (endpoint == null) {
            Emit("error", flow == 1 ? "no_input_device" : "no_output_device");
            return 2;
        }
        int before = ReadLevel(endpoint);
        bool mutedBefore = ReadMute(endpoint);
        Emit("previous", before.ToString());
        Emit("previous_muted", mutedBefore ? "true" : "false");

        int amount = 10;
        if (amountArg != null) {
            int parsed;
            if (!int.TryParse(amountArg, out parsed)) { Emit("error", "bad_number"); return 5; }
            amount = parsed;
        }

        Guid context = Guid.Empty;
        if (op == "get") {
            // read only
        } else if (op == "set" || op == "up" || op == "down") {
            if (op == "set" && amountArg == null) { Emit("error", "missing_level"); return 5; }
            int target = op == "set" ? amount : op == "up" ? before + amount : before - amount;
            target = Math.Max(0, Math.Min(100, target));
            Check(endpoint.SetMasterVolumeLevelScalar(target / 100f, ref context));
            // Moving the slider above zero unmutes, matching the Windows flyout.
            if (target > 0 && mutedBefore) Check(endpoint.SetMute(false, ref context));
        } else if (op == "mute" || op == "unmute" || op == "togglemute") {
            bool mute = op == "mute" ? true : op == "unmute" ? false : !mutedBefore;
            Check(endpoint.SetMute(mute, ref context));
        } else {
            Emit("error", "unknown_operation");
            return 5;
        }

        Thread.Sleep(op == "get" ? 0 : 60);
        Emit("current", ReadLevel(endpoint).ToString());
        Emit("muted", ReadMute(endpoint) ? "true" : "false");
        return 0;
    }

    static int ReadLevel(IAudioEndpointVolume endpoint) {
        float level;
        Check(endpoint.GetMasterVolumeLevelScalar(out level));
        return (int)Math.Round(level * 100f);
    }

    static bool ReadMute(IAudioEndpointVolume endpoint) {
        bool muted;
        Check(endpoint.GetMute(out muted));
        return muted;
    }

    static void Check(int hr) {
        if (hr < 0) Marshal.ThrowExceptionForHR(hr);
    }

    static IAudioEndpointVolume DefaultEndpoint(int flow) {
        var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
        IMMDevice device;
        // flow: 0=eRender, 1=eCapture; role: 1=eMultimedia
        int hr = enumerator.GetDefaultAudioEndpoint(flow, 1, out device);
        if (hr < 0 || device == null) return null;
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object activated;
        // CLSCTX_ALL = 23
        Check(device.Activate(ref iid, 23, IntPtr.Zero, out activated));
        return (IAudioEndpointVolume)activated;
    }

    // ------------------------------------------------------------- audio endpoints
    static string GetDeviceFriendlyName(IMMDevice dev) {
        try {
            IPropertyStore store;
            if (dev.OpenPropertyStore(0, out store) < 0 || store == null) return "";
            var pkey = new PROPERTYKEY {
                fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"),
                pid = 14
            };
            PROPVARIANT pv;
            int hr = store.GetValue(ref pkey, out pv);
            if (hr >= 0 && pv.vt == 31 && pv.p != IntPtr.Zero) {
                string s = Marshal.PtrToStringUni(pv.p) ?? "";
                PropVariantClear(ref pv);
                return s;
            }
            PropVariantClear(ref pv);
        } catch { }
        return "";
    }

    static string TryDefaultId(IMMDeviceEnumerator enumerator, int flow) {
        try {
            IMMDevice def;
            if (enumerator.GetDefaultAudioEndpoint(flow, 1, out def) >= 0 && def != null) {
                string id;
                if (def.GetId(out id) >= 0) return id ?? "";
            }
        } catch { }
        return "";
    }

    static int AudioListCommand() {
        var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumeratorComObject();
        foreach (int flow in new[] { 0, 1 }) { // 0=output(render), 1=input(capture)
            string flowName = flow == 0 ? "output" : "input";
            string defId = TryDefaultId(enumerator, flow);
            IntPtr colPtr;
            int hr = enumerator.EnumAudioEndpoints(flow, 1, out colPtr); // DEVICE_STATE_ACTIVE=1
            if (hr < 0 || colPtr == IntPtr.Zero) continue;
            var col = (IMMDeviceCollection)Marshal.GetObjectForIUnknown(colPtr);
            Marshal.Release(colPtr);
            uint count = 0;
            col.GetCount(out count);
            for (uint i = 0; i < count; i++) {
                IMMDevice dev;
                if (col.Item(i, out dev) < 0 || dev == null) continue;
                string id = "";
                dev.GetId(out id);
                string name = GetDeviceFriendlyName(dev);
                if (string.IsNullOrEmpty(name)) continue;
                bool isDef = !string.IsNullOrEmpty(defId) && string.Equals(id, defId, StringComparison.OrdinalIgnoreCase);
                Console.WriteLine("device=" + flowName + "|" + (isDef ? "1" : "0") + "|" + id + "|" + name.Replace('|', ' '));
            }
        }
        return 0;
    }

    static int AudioDefaultCommand(string flowArg, string devId) {
        var policy = (IPolicyConfig)new PolicyConfigClientComObject();
        foreach (int role in new[] { 0, 1, 2 }) { // eConsole, eMultimedia, eCommunications
            int hr = policy.SetDefaultEndpoint(devId, role);
            if (hr < 0) {
                Emit("error", "set_default_failed");
                Emit("hr", hr.ToString());
                return 4;
            }
        }
        Emit("switched", "true");
        Emit("flow", flowArg);
        Emit("id", devId);
        return 0;
    }

    // ------------------------------------------------------------- bluetooth devices
    static int BtListCommand(bool scanNearby) {
        var entries = new List<string>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        // Query paired and (if requested) unpaired classic + LE Bluetooth devices
        foreach (bool paired in (scanNearby ? new[] { true, false } : new[] { true })) {
            foreach (string sel in new[] {
                BluetoothDevice.GetDeviceSelectorFromPairingState(paired),
                BluetoothLEDevice.GetDeviceSelectorFromPairingState(paired)
            }) {
                try {
                    var list = Await(DeviceInformation.FindAllAsync(sel));
                    foreach (var d in list) {
                        string name = (d.Name ?? "").Trim();
                        if (string.IsNullOrEmpty(name) || seen.Contains(d.Id)) continue;
                        seen.Add(d.Id);
                        string conn = "0";
                        if (paired) {
                            try {
                                if (d.Id.IndexOf("BluetoothLE", StringComparison.OrdinalIgnoreCase) >= 0) {
                                    var le = Await(BluetoothLEDevice.FromIdAsync(d.Id));
                                    if (le != null && le.ConnectionStatus == BluetoothConnectionStatus.Connected) conn = "1";
                                } else {
                                    var bt = Await(BluetoothDevice.FromIdAsync(d.Id));
                                    if (bt != null && bt.ConnectionStatus == BluetoothConnectionStatus.Connected) conn = "1";
                                }
                            } catch { }
                        }
                        entries.Add("bt=" + (paired ? "1" : "0") + "|" + conn + "|" + d.Id.Replace('|', '_') + "|" + name.Replace('|', ' '));
                    }
                } catch { }
            }
        }
        foreach (var line in entries) Console.WriteLine(line);
        Emit("count", entries.Count.ToString());
        return 0;
    }

    static int BtConnCommand(string op, string needle) {
        bool enable = op == "connect";
        string low = needle.Trim().ToLowerInvariant();
        BLUETOOTH_DEVICE_SEARCH_PARAMS p = new BLUETOOTH_DEVICE_SEARCH_PARAMS {
            dwSize = (uint)Marshal.SizeOf(typeof(BLUETOOTH_DEVICE_SEARCH_PARAMS)),
            fReturnAuthenticated = true,
            fReturnRemembered = true,
            fReturnUnknown = false,
            fReturnConnected = true,
            fIssueInquiry = false,
            cTimeoutMultiplier = 1,
            hRadio = IntPtr.Zero
        };
        BLUETOOTH_DEVICE_INFO info = new BLUETOOTH_DEVICE_INFO {
            dwSize = (uint)Marshal.SizeOf(typeof(BLUETOOTH_DEVICE_INFO))
        };
        IntPtr find = BluetoothFindFirstDevice(ref p, ref info);
        if (find == IntPtr.Zero) {
            Emit("error", "no_paired_devices");
            return 2;
        }
        var matches = new List<BLUETOOTH_DEVICE_INFO>();
        try {
            do {
                string n = (info.szName ?? "").Trim();
                if (!string.IsNullOrEmpty(n) && n.ToLowerInvariant().Contains(low)) {
                    matches.Add(info);
                }
            } while (BluetoothFindNextDevice(find, ref info));
        } finally {
            BluetoothFindDeviceClose(find);
        }
        if (matches.Count == 0) {
            Emit("error", "device_not_found");
            return 2;
        }
        uint flags = enable ? 1u : 0u; // BLUETOOTH_SERVICE_ENABLE=1, DISABLE=0
        Guid[] audioServices = new[] {
            new Guid("0000110B-0000-1000-8000-00805F9B34FB"), // AudioSink (A2DP)
            new Guid("0000111E-0000-1000-8000-00805F9B34FB"), // Handsfree (HFP)
            new Guid("00001108-0000-1000-8000-00805F9B34FB"), // Headset (HSP)
        };
        int okCount = 0;
        uint lastErr = 0;
        string matchedName = matches[0].szName;
        foreach (var cand in matches) {
            var item = cand;
            int perCand = 0;
            foreach (Guid svc in audioServices) {
                Guid g = svc;
                uint res = BluetoothSetServiceState(IntPtr.Zero, ref item, ref g, flags);
                if (res == 0) { perCand++; okCount++; }
                else lastErr = res;
            }
            if (perCand > 0) {
                matchedName = item.szName;
                break;
            }
        }
        Emit("name", matchedName);
        Emit("services_updated", okCount.ToString());
        Emit("last_code", lastErr.ToString());
        return okCount > 0 ? 0 : 4;
    }

    // ------------------------------------------------------------- Windows UI Automation
    sealed class UiaNodeInfo {
        public string TypeName;
        public string Name;
        public string AutoId;
        public int X, Y, W, H, Cx, Cy;
        public bool Enabled;
    }

    static string CleanUiaField(string s) {
        if (string.IsNullOrEmpty(s)) return "";
        return s.Replace('\r', ' ').Replace('\n', ' ').Replace('|', ' ').Trim();
    }

    static List<UiaNodeInfo> WalkUiaElements(IntPtr hwnd, int maxEmit, int maxVisit, int maxMs) {
        var results = new List<UiaNodeInfo>();
        if (hwnd == IntPtr.Zero) hwnd = GetForegroundWindow();
        if (hwnd == IntPtr.Zero) return results;
        AutomationElement root = null;
        try { root = AutomationElement.FromHandle(hwnd); } catch { return results; }
        if (root == null) return results;

        var interactive = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            "Button", "MenuItem", "TabItem", "Hyperlink", "CheckBox",
            "RadioButton", "Edit", "ComboBox", "ListItem", "TreeItem",
            "SplitButton", "Document", "Slider", "Text"
        };

        var sw = Stopwatch.StartNew();
        var walker = TreeWalker.ControlViewWalker;
        var queue = new Queue<Tuple<AutomationElement, int>>();
        queue.Enqueue(Tuple.Create(root, 0));
        int visited = 0;

        while (queue.Count > 0 && visited < maxVisit && results.Count < maxEmit && sw.ElapsedMilliseconds < maxMs) {
            var item = queue.Dequeue();
            var el = item.Item1;
            int depth = item.Item2;
            visited++;

            try {
                var cur = el.Current;
                if (!cur.IsOffscreen) {
                    string rawType = cur.ControlType != null ? (cur.ControlType.ProgrammaticName ?? "") : "";
                    string typeName = rawType.StartsWith("ControlType.") ? rawType.Substring(12) : rawType;
                    string name = CleanUiaField(cur.Name);
                    string autoId = CleanUiaField(cur.AutomationId);
                    Rect rc = cur.BoundingRectangle;
                    if (depth > 0 && !rc.IsEmpty && !double.IsInfinity(rc.Width) && !double.IsInfinity(rc.Height)
                        && rc.Width >= 4 && rc.Height >= 4 && interactive.Contains(typeName)
                        && (!string.IsNullOrEmpty(name) || !string.IsNullOrEmpty(autoId))) {
                        int ix = (int)Math.Round(rc.Left);
                        int iy = (int)Math.Round(rc.Top);
                        int iw = (int)Math.Round(rc.Width);
                        int ih = (int)Math.Round(rc.Height);
                        results.Add(new UiaNodeInfo {
                            TypeName = typeName,
                            Name = name.Length > 96 ? name.Substring(0, 96) : name,
                            AutoId = autoId.Length > 64 ? autoId.Substring(0, 64) : autoId,
                            X = ix, Y = iy, W = iw, H = ih,
                            Cx = ix + iw / 2, Cy = iy + ih / 2,
                            Enabled = cur.IsEnabled,
                        });
                    }
                    if (depth < 9) {
                        AutomationElement child = walker.GetFirstChild(el);
                        int sibs = 0;
                        while (child != null && sibs < 80 && visited + queue.Count < maxVisit) {
                            queue.Enqueue(Tuple.Create(child, depth + 1));
                            child = walker.GetNextSibling(child);
                            sibs++;
                        }
                    }
                }
            } catch { }
        }
        return results;
    }

    static int UiaListCommand(IntPtr hwnd, int limit) {
        var nodes = WalkUiaElements(hwnd, limit, 450, 320);
        foreach (var n in nodes) {
            Console.WriteLine(
                "uia=" + n.TypeName + "|" + n.Cx + "," + n.Cy + "|"
                + n.X + "," + n.Y + "," + n.W + "," + n.H + "|"
                + n.Name + "|" + n.AutoId
            );
        }
        Emit("count", nodes.Count.ToString());
        return 0;
    }

    static int UiaFindCommand(IntPtr hwnd, string query) {
        string q = (query ?? "").Trim().ToLowerInvariant();
        if (string.IsNullOrEmpty(q)) { Emit("found", "0"); return 2; }
        var stop = new HashSet<string> { "the", "a", "an", "on", "in", "button", "tab", "icon", "link", "box", "menu", "item" };
        string[] rawTokens = q.Split(new[] { ' ', '\t', ',', '.', ':' }, StringSplitOptions.RemoveEmptyEntries);
        string[] coreTokens = rawTokens.Where(t => !stop.Contains(t)).ToArray();
        if (coreTokens.Length == 0) coreTokens = rawTokens;
        string cleanQ = string.Join(" ", coreTokens);

        var nodes = new List<UiaNodeInfo>();
        try {
            IntPtr menuHwnd = FindWindow("#32768", null);
            if (menuHwnd != IntPtr.Zero) {
                nodes.AddRange(WalkUiaElements(menuHwnd, 80, 200, 140));
            }
            var root = AutomationElement.RootElement;
            if (root != null) {
                var walker = TreeWalker.ControlViewWalker;
                AutomationElement child = walker.GetFirstChild(root);
                int topCount = 0;
                while (child != null && topCount < 25) {
                    topCount++;
                    try {
                        var cur = child.Current;
                        if (!cur.IsOffscreen && (cur.ControlType == ControlType.Menu || (cur.ClassName ?? "").IndexOf("Menu", StringComparison.OrdinalIgnoreCase) >= 0)) {
                            IntPtr mh = new IntPtr(cur.NativeWindowHandle);
                            if (mh != IntPtr.Zero && mh != menuHwnd) {
                                nodes.AddRange(WalkUiaElements(mh, 60, 160, 120));
                            }
                        }
                    } catch { }
                    child = walker.GetNextSibling(child);
                }
            }
        } catch { }
        nodes.AddRange(WalkUiaElements(hwnd, 180, 600, 380));
        UiaNodeInfo best = null;
        int bestScore = 0;

        foreach (var n in nodes) {
            string nl = n.Name.ToLowerInvariant();
            string il = n.AutoId.ToLowerInvariant();
            string combined = (nl + " " + il).Trim();
            if (string.IsNullOrEmpty(combined)) continue;

            int score = 0;
            if (nl == q || nl == cleanQ || il == cleanQ) score = 120;
            else if (!string.IsNullOrEmpty(cleanQ) && (nl.StartsWith(cleanQ) || nl.StartsWith(q))) score = 96;
            else if (!string.IsNullOrEmpty(cleanQ) && nl.Contains(cleanQ)) score = nl.Length <= cleanQ.Length + 12 ? 90 : 84;
            else if (coreTokens.Length > 0) {
                int matched = 0;
                foreach (string tok in coreTokens) {
                    if (combined.Contains(tok)) matched++;
                }
                if (matched == coreTokens.Length) score = Math.Min(88, 76 + coreTokens.Length * 3);
                else if (matched > 0) score = (matched * 64) / coreTokens.Length;
            }

            if (score > 0) {
                string tl = n.TypeName.ToLowerInvariant();
                if ((q.Contains("button") && tl == "button")
                    || (q.Contains("tab") && tl == "tabitem")
                    || (q.Contains("link") && tl == "hyperlink")
                    || ((q.Contains("box") || q.Contains("search") || q.Contains("input")) && tl == "edit")
                    || (q.Contains("menu") && tl == "menuitem")
                    || (q.Contains("check") && tl == "checkbox")) {
                    score += 10;
                }
                if (!n.Enabled) score -= 25;
                if (n.TypeName == "Text" && score < 115) score -= 8;
                if (score > bestScore) {
                    bestScore = score;
                    best = n;
                }
            }
        }

        if (best == null || bestScore <= 0) {
            Emit("found", "0");
            return 2;
        }
        Emit("found", "1");
        Emit("score", bestScore.ToString());
        Emit("type", best.TypeName);
        Emit("name", best.Name);
        Emit("id", best.AutoId);
        Emit("cx", best.Cx.ToString());
        Emit("cy", best.Cy.ToString());
        Emit("rect", best.X + "," + best.Y + "," + best.W + "," + best.H);
        return 0;
    }

    [DllImport("user32.dll")]
    static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr FindWindow(string lpClassName, string lpWindowName);

    [DllImport("ole32.dll")]
    static extern int PropVariantClear(ref PROPVARIANT pvar);

    [DllImport("bthprops.cpl", SetLastError = true)]
    static extern IntPtr BluetoothFindFirstDevice(ref BLUETOOTH_DEVICE_SEARCH_PARAMS pbtsp, ref BLUETOOTH_DEVICE_INFO pbtdi);

    [DllImport("bthprops.cpl", SetLastError = true)]
    static extern bool BluetoothFindNextDevice(IntPtr hFind, ref BLUETOOTH_DEVICE_INFO pbtdi);

    [DllImport("bthprops.cpl", SetLastError = true)]
    static extern bool BluetoothFindDeviceClose(IntPtr hFind);

    [DllImport("bthprops.cpl", SetLastError = true)]
    static extern uint BluetoothSetServiceState(IntPtr hRadio, ref BLUETOOTH_DEVICE_INFO pbtdi, ref Guid pGuidService, uint dwServiceFlags);
}

// Core Audio COM interop. Placeholder methods keep the vtable order exact.
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class MMDeviceEnumeratorComObject { }

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
    [PreserveSig] int Activate(ref Guid iid, int clsCtx, IntPtr activationParams,
                               [MarshalAs(UnmanagedType.IUnknown)] out object instance);
    [PreserveSig] int OpenPropertyStore(int stgmAccess, out IPropertyStore properties);
    [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
    [PreserveSig] int GetState(out int pdwState);
}

[ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceCollection {
    [PreserveSig] int GetCount(out uint pcDevices);
    [PreserveSig] int Item(uint nDevice, out IMMDevice ppDevice);
}

[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore {
    [PreserveSig] int GetCount(out uint cProps);
    [PreserveSig] int GetAt(uint iProp, out PROPERTYKEY pkey);
    [PreserveSig] int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
    [PreserveSig] int SetValue(ref PROPERTYKEY key, ref PROPVARIANT propvar);
    [PreserveSig] int Commit();
}

[StructLayout(LayoutKind.Sequential)]
struct PROPERTYKEY {
    public Guid fmtid;
    public uint pid;
}

[StructLayout(LayoutKind.Sequential)]
struct PROPVARIANT {
    public ushort vt;
    ushort r1, r2, r3;
    public IntPtr p;
    public IntPtr p2;
}

[ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")]
class PolicyConfigClientComObject { }

[ComImport, Guid("F8679F50-850A-41CF-9C72-430F290290C8"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPolicyConfig {
    [PreserveSig] int GetMixFormat([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, out IntPtr ppFormat);
    [PreserveSig] int GetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int bDefault, out IntPtr ppFormat);
    [PreserveSig] int ResetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName);
    [PreserveSig] int SetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, IntPtr pEndpointFormat, IntPtr mixFormat);
    [PreserveSig] int GetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int bDefault, out long pmftDefaultPeriod, out long pmftMinPeriod);
    [PreserveSig] int SetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, ref long pmftPeriod);
    [PreserveSig] int GetShareMode([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, out IntPtr pMode);
    [PreserveSig] int SetShareMode([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, IntPtr mode);
    [PreserveSig] int GetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int bFxStore, ref PROPERTYKEY key, out PROPVARIANT pv);
    [PreserveSig] int SetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int bFxStore, ref PROPERTYKEY key, ref PROPVARIANT pv);
    [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int role);
    [PreserveSig] int SetEndpointVisibility([MarshalAs(UnmanagedType.LPWStr)] string pszDeviceName, int bVisible);
}

[StructLayout(LayoutKind.Sequential)]
struct BLUETOOTH_DEVICE_SEARCH_PARAMS {
    public uint dwSize;
    [MarshalAs(UnmanagedType.Bool)] public bool fReturnAuthenticated;
    [MarshalAs(UnmanagedType.Bool)] public bool fReturnRemembered;
    [MarshalAs(UnmanagedType.Bool)] public bool fReturnUnknown;
    [MarshalAs(UnmanagedType.Bool)] public bool fReturnConnected;
    [MarshalAs(UnmanagedType.Bool)] public bool fIssueInquiry;
    public byte cTimeoutMultiplier;
    public IntPtr hRadio;
}

[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
struct BLUETOOTH_DEVICE_INFO {
    public uint dwSize;
    public ulong Address;
    public uint ulClassofDevice;
    [MarshalAs(UnmanagedType.Bool)] public bool fConnected;
    [MarshalAs(UnmanagedType.Bool)] public bool fRemembered;
    [MarshalAs(UnmanagedType.Bool)] public bool fAuthenticated;
    [MarshalAs(UnmanagedType.ByValArray, SizeConst = 8)] public ushort[] stLastSeen;
    [MarshalAs(UnmanagedType.ByValArray, SizeConst = 8)] public ushort[] stLastUsed;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 248)] public string szName;
}

[ComImport, Guid("5CDF2C82-841E-4546-9722-0CF74078229A"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
    [PreserveSig] int RegisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int UnregisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int GetChannelCount(out uint count);
    [PreserveSig] int SetMasterVolumeLevel(float levelDb, ref Guid context);
    [PreserveSig] int SetMasterVolumeLevelScalar(float level, ref Guid context);
    [PreserveSig] int GetMasterVolumeLevel(out float levelDb);
    [PreserveSig] int GetMasterVolumeLevelScalar(out float level);
    [PreserveSig] int SetChannelVolumeLevel(uint channel, float levelDb, ref Guid context);
    [PreserveSig] int SetChannelVolumeLevelScalar(uint channel, float level, ref Guid context);
    [PreserveSig] int GetChannelVolumeLevel(uint channel, out float levelDb);
    [PreserveSig] int GetChannelVolumeLevelScalar(uint channel, out float level);
    [PreserveSig] int SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, ref Guid context);
    [PreserveSig] int GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
}
