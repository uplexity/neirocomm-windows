using System;
using System.IO;
using System.Net;
using System.Text;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Threading;

namespace Neirocomm {
    internal static class Api {
        const string Base = "https://api.neirocomm.ru/api/desktop/windows/";

        // Deliberately separate from browser and Telegram authentication.
        static HttpWebRequest Request(Uri target) {
            var request = (HttpWebRequest)WebRequest.Create(target);
            request.AllowAutoRedirect = false;
            request.UseDefaultCredentials = false;
            request.Timeout = 30000;
            request.ReadWriteTimeout = 90000;
            request.UserAgent = "neirocomm-setup/2.0";
            return request;
        }

        static HttpWebResponse Descriptor(string secret) {
            var request = Request(new Uri(Base + "release"));
            request.Headers[HttpRequestHeader.Authorization] = "Bearer " + secret;
            var response = (HttpWebResponse)request.GetResponse();
            if (response.StatusCode == HttpStatusCode.OK) return response;
            response.Dispose();
            throw new InvalidDataException();
        }

        internal static Release Latest(string secret) {
            using (var response = Descriptor(secret))
            using (var reader = new StreamReader(response.GetResponseStream(), Encoding.ASCII, false)) {
                char[] chars = new char[2049];
                int n = reader.ReadBlock(chars, 0, chars.Length);
                return new Release(new string(chars, 0, n));
            }
        }

        internal static Uri Package(Release r) {
            return new Uri("https://github.com/uplexity/neirocomm-windows/releases/download/v"
                + r.Version + "/neirocomm.exe");
        }

        internal static HttpWebRequest PublicRequest(Uri url) {
            if (url.Scheme != Uri.UriSchemeHttps || !url.IsDefaultPort || url.UserInfo.Length != 0 ||
                (url.Host != "github.com" && url.Host != "release-assets.githubusercontent.com" &&
                 url.Host != "objects.githubusercontent.com")) throw new InvalidDataException();
            return Request(url);
        }

        // A fresh anonymous request for every hop. Never pass an installation key
        // or a browser cookie to the release host, including on CDN redirects.
        internal static void Fetch(Release r, Stream dest, Action<int> progress) {
            Uri url = Package(r);
            for (int attempt=0; attempt<5; attempt++) {
                using (var response=(HttpWebResponse)PublicRequest(url).GetResponse()) {
                    int code=(int)response.StatusCode;
                    if (code==301 || code==302 || code==303 || code==307 || code==308) {
                        string location=response.Headers["Location"];
                        if (String.IsNullOrEmpty(location)) throw new InvalidDataException();
                        url=new Uri(url,location);
                        continue;
                    }
                    if (code!=200 || (response.ContentLength!=-1 && response.ContentLength!=r.Size))
                        throw new InvalidDataException();
                    using (var input=response.GetResponseStream()) Copy(input,dest,r.Size,progress);
                    return;
                }
            }
            throw new InvalidDataException();
        }

        internal static void Install(Release r, string local, Stream dest, Action<int> progress) {
            if (local!=null && r.Matches(local)) {
                using(var input=File.OpenRead(local)) Copy(input,dest,r.Size,progress);
            } else Fetch(r,dest,progress);
        }

        internal static void Copy(Stream input, Stream dest, long size, Action<int> progress) {
            var buffer = new byte[65536];
            long bytes = 0;
            int n, last = -1;
            while ((n = input.Read(buffer, 0, buffer.Length)) > 0) {
                bytes += n;
                if (bytes > size) throw new InvalidDataException();
                dest.Write(buffer, 0, n);
                int percent = (int)(bytes * 100 / size);
                if (last != percent) progress(last = percent);
            }
            if (bytes != size) throw new EndOfStreamException();
        }
    }

    internal sealed class Updates {
        internal readonly string Root;
        readonly string packages;
        internal Updates(string root) {
            Root = root;
            packages = Path.Combine(root, "versions");
        }

        internal static void Write(string dest, Action<FileStream> save) {
            string file = dest + "." + Guid.NewGuid().ToString("N") + ".part";
            try {
                using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                    save(output);
                    output.Flush(true);
                }
                if (File.Exists(dest)) File.Replace(file, dest, null);
                else File.Move(file, dest);
            } finally { File.Delete(file); }
        }

        internal void Store(string name, string value) {
            byte[] data = Encoding.ASCII.GetBytes(value);
            Write(Path.Combine(Root, name), f => f.Write(data, 0, data.Length));
        }
        internal string Read(string name) {
            var file = Path.Combine(Root, name);
            return File.Exists(file) ? File.ReadAllText(file) : "";
        }
        internal string Key {
            get {
                try {
                    return Encoding.ASCII.GetString(ProtectedData.Unprotect(
                        File.ReadAllBytes(Path.Combine(Root,"updates.bin")), null, DataProtectionScope.CurrentUser));
                } catch (IOException) { return ""; }
                  catch (CryptographicException) { return ""; }
            }
            set {
                byte[] data = ProtectedData.Protect(Encoding.ASCII.GetBytes(value), null, DataProtectionScope.CurrentUser);
                Write(Path.Combine(Root, "updates.bin"), f => f.Write(data, 0, data.Length));
            }
        }

        internal string Binary(Release r) {
            return Path.Combine(packages,r.Version.ToString(),"neirocomm.exe");
        }
        internal Release Load(string name) {
            try {
                var raw = Read(name);
                if (raw.Length == 0) return null;
                var r = new Release(raw);
                return r.Matches(Binary(r)) ? r : null;
            } catch (Exception) { return null; }
        }

        internal static bool Probe(string exe) {
            using (var p = Process.Start(new ProcessStartInfo(exe, "--self-test") {
                WorkingDirectory = Path.GetDirectoryName(exe), UseShellExecute = false, CreateNoWindow = true
            })) {
                return p.WaitForExit(90000) && p.ExitCode == 0;
            }
        }

        // A signed descriptor is the only source of the package version and size.
        // Neither the server nor any unsigned field can choose a path or command.
        internal void Stage(Release next, Action<Stream> fetch, Func<string,bool> probe) {
            string current = Read("current.txt");
            if (current.Length > 0) {
                Release old = new Release(current);
                if (next.Version < old.Version || (next.Version == old.Version && next.Digest != old.Digest))
                    throw new InvalidDataException();
                if (next.Version == old.Version && old.Matches(Binary(old))) return;
            }
            var pending = Load("next.txt");
            if (pending != null && pending.Version >= next.Version) return;
            if (Read("rejected.txt") == next.Digest) throw new InvalidDataException();
            string exe = Binary(next);
            Directory.CreateDirectory(Path.GetDirectoryName(exe));
            if (!next.Matches(exe)) {
                string temp = Path.Combine(Path.GetDirectoryName(exe),Guid.NewGuid().ToString("N")+".part");
                try {
                    using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                        fetch(output);
                        output.Flush(true);
                    }
                    if (!next.Matches(temp)) throw new CryptographicException();
                    if (File.Exists(exe)) File.Replace(temp,exe,null);
                    else File.Move(temp,exe);
                } finally { File.Delete(temp); }
            }
            if (!probe(exe)) throw new InvalidDataException();
            Store("next.txt",next.Manifest);
        }

        internal Release Activate() {
            Release current = Load("current.txt");
            Release next = Load("next.txt");
            if (next != null && (current == null || next.Version > current.Version)
                && next.Digest != Read("rejected.txt")) {
                if (current != null) Store("previous.txt",current.Manifest);
                Store("current.txt",next.Manifest);
                current = next;
            }
            File.Delete(Path.Combine(Root,"next.txt"));
            return current ?? Load("previous.txt");
        }

        internal Release Rollback(Release failed) {
            var previous = Load("previous.txt");
            if (previous == null || previous.Version >= failed.Version) return null;
            Store("rejected.txt",failed.Digest);
            Store("current.txt",previous.Manifest);
            return previous;
        }

        internal void Check() {
            try {
                string secret = Key;
                if (secret.Length != 64) return;
                Release latest = Api.Latest(secret);
                Stage(latest, s => Api.Fetch(latest,s,p => {}), Probe);
            } catch (WebException e) {
                if (e.Response != null) e.Response.Close();
            } catch (Exception) {
                // Offline, expired subscription or failed validation. Never
                // replace a known working binary or interrupt a running job.
            }
        }

        internal void Clean(bool uninstall) {
            if (!Directory.Exists(packages)) return;
            if ((File.GetAttributes(packages) & FileAttributes.ReparsePoint) != 0) return;
            foreach (string path in Directory.GetDirectories(packages)) {
                string version = Path.GetFileName(path);
                if (!Release.ValidVersion(version) || (File.GetAttributes(path)&FileAttributes.ReparsePoint)!=0) continue;
                if (!uninstall && Array.Exists(new[]{"current.txt","previous.txt","next.txt"}, name =>
                        Read(name).StartsWith(Release.Platform+"\n"+version+"\n",StringComparison.Ordinal))) continue;
                try {
                    File.Delete(Path.Combine(path,"neirocomm.exe"));
                    foreach (var part in Directory.GetFiles(path,"*.part")) {
                        Guid id;
                        if (Guid.TryParseExact(Path.GetFileNameWithoutExtension(part),"N",out id)) File.Delete(part);
                    }
                    if (Directory.GetFileSystemEntries(path).Length == 0) Directory.Delete(path);
                } catch (IOException) { }
            }
            if (uninstall && Directory.GetFileSystemEntries(packages).Length == 0) Directory.Delete(packages);
        }
    }
}
