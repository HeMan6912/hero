// Toggle a Windows radio (Bluetooth / Wi-Fi) using the Windows Runtime API.
// No audio; no network. Compiled on demand with the existing .NET compiler.
using System;
using System.Linq;
using System.Threading;
using Windows.Devices.Radios;
using Windows.Foundation;

class RadioController {
    static int Main(string[] args) {
        string kind = args.Length > 0 ? args[0].ToLowerInvariant() : "bluetooth";
        RadioKind target;
        if (kind == "wifi" || kind == "wi-fi") target = RadioKind.WiFi;
        else if (kind == "bluetooth") target = RadioKind.Bluetooth;
        else { Console.WriteLine("ERROR:unknown_kind"); return 5; }
        try {
            var radios = Await(Radio.GetRadiosAsync());
            var radio = radios.FirstOrDefault(r => r.Kind == target);
            if (radio == null) { Console.WriteLine("ERROR:not_found"); return 2; }
            RadioState previous = radio.State;
            RadioState desired = previous == RadioState.On ? RadioState.Off : RadioState.On;
            RadioAccessStatus status = Await(radio.SetStateAsync(desired));
            // Re-query current state because SetStateAsync may complete before
            // the OS finishes applying it.
            Thread.Sleep(150);
            radios = Await(Radio.GetRadiosAsync());
            radio = radios.FirstOrDefault(r => r.Kind == target);
            RadioState now = radio != null ? radio.State : previous;
            Console.WriteLine("previous=" + previous.ToString().ToLowerInvariant());
            Console.WriteLine("desired=" + desired.ToString().ToLowerInvariant());
            Console.WriteLine("status=" + status.ToString().ToLowerInvariant());
            Console.WriteLine("current=" + now.ToString().ToLowerInvariant());
            return status == RadioAccessStatus.Allowed ? 0 : 3;
        } catch (Exception ex) {
            Console.WriteLine("ERROR:" + ex.Message);
            return 4;
        }
    }

    static T Await<T>(IAsyncOperation<T> op) {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(10);
        if (op.Status == AsyncStatus.Error) throw op.ErrorCode;
        return op.GetResults();
    }
}
