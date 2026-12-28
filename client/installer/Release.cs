using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Reflection;
using System.Security.Cryptography;

namespace Neirocomm {
    internal sealed class Release {
        internal const long Limit = 512 * 1024 * 1024;
        internal const string Platform = "neirocomm/windows-x64/v1";
        internal readonly Version Version;
        internal readonly long Size;
        internal readonly string Digest, Manifest;

        internal static string Hex(byte[] data) {
            return BitConverter.ToString(data).Replace("-", "").ToLowerInvariant();
        }

        internal static string Hash(string path) {
            using (var sha = SHA256.Create())
            using (var input = File.OpenRead(path)) return Hex(sha.ComputeHash(input));
        }

        internal static string Fingerprint(string secret) {
            using (var sha = SHA256.Create())
                return Hex(sha.ComputeHash(Encoding.ASCII.GetBytes("neirocomm-install:" + secret)));
        }

        internal static string Trust() {
            using (var input = Assembly.GetExecutingAssembly().GetManifestResourceStream("trust.xml"))
            using (var reader = new StreamReader(input)) return reader.ReadToEnd();
        }

        internal static bool ValidVersion(string value) {
            return Regex.IsMatch(value, @"\A(0|[1-9][0-9]{0,5})(\.(0|[1-9][0-9]{0,5})){2}\z");
        }

        internal Release(string raw) {
            if (raw.Length > 2048) throw new InvalidDataException();
            string[] part = raw.Split('\n');
            if (part.Length != 5 || part[0] != Platform || !ValidVersion(part[1])
                || !Regex.IsMatch(part[2], @"\A[1-9][0-9]{0,8}\z")
                || !Regex.IsMatch(part[3], @"\A[a-f0-9]{64}\z")
                || !Regex.IsMatch(part[4], @"\A[A-Za-z0-9+/]{512}\z"))
                throw new InvalidDataException();
            using (var rsa = new RSACryptoServiceProvider(new CspParameters(24))) {
                rsa.PersistKeyInCsp = false;
                rsa.FromXmlString(Trust());
                byte[] payload = Encoding.ASCII.GetBytes(string.Join("\n", part, 0, 4));
                if (!rsa.VerifyData(payload, "SHA256", Convert.FromBase64String(part[4])))
                    throw new CryptographicException();
            }
            Manifest = raw;
            Version = new Version(part[1]);
            Size = long.Parse(part[2], System.Globalization.CultureInfo.InvariantCulture);
            Digest = part[3];
            if (Size > Limit) throw new InvalidDataException();
        }

        internal bool Matches(string path) {
            return File.Exists(path) && new FileInfo(path).Length == Size && Hash(path) == Digest;
        }
    }
}
