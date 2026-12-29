using System;
using System.IO;
using System.Text;
using System.Security.Cryptography;

namespace Neirocomm {
    internal static class Test {
        static void Assert(bool ok) { if (!ok) throw new Exception("Assertion failed"); }
        static void Reject(Action test) {
            try { test(); }
            catch (InvalidDataException) {return;}
            catch (CryptographicException) {return;}
            catch (EndOfStreamException) {return;}
            throw new Exception("Invalid package accepted");
        }

        static void Fixtures(string dir) {
            using (var key = new RSACryptoServiceProvider(3072, new CspParameters(24))) {
                key.PersistKeyInCsp=false;
                File.WriteAllText(Path.Combine(dir,"test.xml"),key.ToXmlString(false));
                for (int i=1;i<=3;i++) {
                    string target=Path.Combine(dir,i+".bin");
                    File.WriteAllText(target, "fixture "+i,Encoding.ASCII);
                    string body=Release.Platform+"\n0.0."+i+"\n"+new FileInfo(target).Length+"\n"+Release.Hash(target);
                    string signature=Convert.ToBase64String(key.SignData(Encoding.ASCII.GetBytes(body),"SHA256"));
                    File.WriteAllText(Path.Combine(dir,i+".txt"),body+"\n"+signature);
                }
            }
        }

        static void Main(string[] args) {
            string dir=args[1];
            if (args[0]=="fixtures") { Fixtures(dir); return; }
            bool real=args[0]=="real";
            string source=real?args[3]:Path.Combine(dir,"1.bin");
            string manifest=File.ReadAllText(real?args[2]:Path.Combine(dir,"1.txt"));
            var r = new Release(manifest);
            Assert(r.Matches(source));
            var url=Api.Package(r);
            Assert(url.AbsoluteUri=="https://github.com/uplexity/neirocomm-windows/releases/download/v"+r.Version+"/neirocomm.exe");
            foreach (var uri in new[]{url,new Uri("https://release-assets.githubusercontent.com/github-production-release-asset/example")}) {
                var request=Api.PublicRequest(uri);
                Assert(!request.AllowAutoRedirect && request.Headers["Authorization"]==null &&
                       request.CookieContainer==null && request.Credentials==null);
            }
            foreach (var bad in new[]{"http://github.com/test","https://github.com.example.com/test",
                "https://user@github.com/test","https://github.com:444/test","https://api.neirocomm.ru/test"})
                Reject(()=>Api.PublicRequest(new Uri(bad)));
            Reject(()=>new Release(manifest.Replace(r.Version.ToString(),"4.5.6")));
            Reject(()=>new Release(manifest.Replace(r.Version.ToString(),"../evil")));
            Reject(()=>new Release(manifest.Replace(r.Digest,new string('e',64))));
            Reject(()=>Api.Copy(new MemoryStream(new byte[4]),Stream.Null,2,p=>{}));
            Reject(()=>Api.Copy(new MemoryStream(new byte[1]),Stream.Null,2,p=>{}));
            string root=Path.Combine(dir,"app");
            Directory.CreateDirectory(root);
            string profile=Path.Combine(dir,"device.bin");
            File.WriteAllText(profile,"retained");
            var state=new Updates(root);
            state.Key = new string('d',64);
            Assert(state.Key==new string('d',64) && !state.Read("updates.bin").Contains(state.Key));
            Reject(()=>state.Stage(r,f=>f.WriteByte(0),exe=>{throw new Exception("Ran corrupt app");}));
            Assert(state.Activate()==null);
            Action<Stream> fetch=dest=>Api.Install(r,source,dest,p=>{});
            state.Stage(r,fetch,exe=>!real||Updates.Probe(exe));
            Assert(state.Load("current.txt")==null);
            Assert(state.Activate().Version==r.Version);
            state.Stage(r,f=>{throw new Exception("Redownload");},exe=>false);
            if (!real) {
                fetch=dest=>{using(var f=File.OpenRead(source)) Api.Copy(f,dest,new FileInfo(source).Length,p=>{});};
                var second=new Release(File.ReadAllText(Path.Combine(dir,"2.txt")));
                var third=new Release(File.ReadAllText(Path.Combine(dir,"3.txt")));
                source=Path.Combine(dir,"2.bin");
                Reject(()=>state.Stage(second,fetch,exe=>false));
                Assert(state.Activate().Version==r.Version);
                state.Stage(second,fetch,exe=>true);
                Assert(state.Load("current.txt").Version==r.Version);
                Assert(state.Activate().Version==second.Version);
                Reject(()=>state.Stage(r,fetch,exe=>true));
                source=Path.Combine(dir,"3.bin");
                state.Stage(third,fetch,exe=>true);
                Assert(state.Activate().Version==third.Version);
                Assert(state.Rollback(third).Version==second.Version);
                Assert(state.Activate().Version==second.Version);
                Reject(()=>state.Stage(third,fetch,exe=>true));
            }
            state.Clean(true);
            Assert(File.ReadAllText(profile)=="retained" && !Directory.Exists(Path.Combine(root,"versions")));
            Console.WriteLine(real?"Signed app staged, tested offline, started self-test and preserved profile.":
                "Update, failed probe, rollback, downgrade, tamper, truncation and profile tests passed.");
        }
    }
}
