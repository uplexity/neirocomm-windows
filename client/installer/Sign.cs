using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace Neirocomm {
    // Build workstation only. The setup program contains only the public key.
    internal static class Sign {
        static int Main(string[] args) {
            bool init = args.Length == 2 && args[0] == "init";
            if (!init && !(args.Length == 5 && args[0] == "sign" && Release.ValidVersion(args[2])))
                return 1;
            var config = new CspParameters(24) {
                KeyContainerName = "neirocomm.windows.updates.v1",
                Flags = init ? CspProviderFlags.UseNonExportableKey : CspProviderFlags.UseExistingKey
            };
            using (var key = new RSACryptoServiceProvider(3072, config)) {
                if (key.KeySize != 3072) return 2;
                string pub = key.ToXmlString(false);
                if (init && !File.Exists(args[1])) File.WriteAllText(args[1], pub, Encoding.ASCII);
                if (File.ReadAllText(args[1]) != pub) return 3;
                if (init) return 0;
                long size = new FileInfo(args[3]).Length;
                if (size <= 0 || size > Release.Limit) return 4;
                string payload = Release.Platform + "\n" + args[2] + "\n" +
                    size.ToString(System.Globalization.CultureInfo.InvariantCulture) + "\n" + Release.Hash(args[3]);
                byte[] signature = key.SignData(Encoding.ASCII.GetBytes(payload), "SHA256");
                File.WriteAllText(args[4], payload + "\n" + Convert.ToBase64String(signature), Encoding.ASCII);
                return 0;
            }
        }
    }
}
