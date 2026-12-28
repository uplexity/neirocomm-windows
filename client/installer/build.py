"""Build the installer against a pinned public key. No private signing material."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root=Path(__file__).resolve().parent
sys.path.insert(0,str(root.parent/'window'))
from build_window import extract_compiler
csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
parser=argparse.ArgumentParser()
parser.add_argument("output",type=Path,nargs='?',default=root.parent/'release')
parser.add_argument('--tools',action='store_true')
parser.add_argument('--refresh-icon',action='store_true',help="Recreate the multi-resolution Windows icon from the platform logo")
parser.add_argument('--check',nargs=2,type=Path,metavar=('MANIFEST','EXE'))
args=parser.parse_args()
out=args.output.resolve()
out.mkdir(parents=True,exist_ok=True)
def compile_program(name,target,*sources,compiler=csc):
    subprocess.run([str(compiler),'/nologo','/codepage:65001','/utf8output','/platform:x64','/optimize+','/target:'+target,
                    '/out:'+str(out/name),'/r:System.Security.dll','Release.cs',*sources],
                   cwd=root,check=True)

if args.tools or args.check:
    compile_program('sign.exe','exe','Sign.cs')
    compile_program('verify.exe','exe','/resource:trust.xml,trust.xml','Updates.cs','Test.cs')
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([str(out/'verify.exe'),'fixtures',tmp],check=True)
        compile_program(str(Path(tmp)/'trial.exe'),'exe','/resource:'+str(Path(tmp)/'test.xml')+',trust.xml','Updates.cs','Test.cs')
        subprocess.run([str(Path(tmp)/'trial.exe'),'trial',tmp],check=True,timeout=60)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([str(out/'verify.exe'),'real',tmp,*map(str,args.check)],check=True,timeout=120)
with tempfile.TemporaryDirectory() as tmp:
    utility=Path(tmp)/"assets.exe"
    resources=Path(tmp)/"neirocommSetup.g.resources"
    compile_program(str(utility),'exe','/r:System.Drawing.dll','Assets.cs')
    if args.refresh_icon:
        subprocess.run([str(utility),'--icon','neirocomm.ico'],cwd=root,check=True)
    subprocess.run([str(utility),str(resources)],cwd=root,check=True)
    compile_program('neirocommSetup.exe','winexe','/deterministic+','/resource:trust.xml,trust.xml',
                    '/resource:Setup.xaml,Setup.xaml','/resource:assets/wordmark.path,wordmark.path',
                    '/resource:'+str(resources)+','+resources.name,
                    '/win32icon:neirocomm.ico','/resource:neirocomm.ico,neirocomm.ico','/win32manifest:app.manifest',
                    '/lib:'+str(csc.parent/'WPF'),'/r:System.Xaml.dll','/r:WindowsBase.dll',
                    '/r:PresentationCore.dll','/r:PresentationFramework.dll',
                    '/r:Microsoft.CSharp.dll','Updates.cs','Program.cs','SetupView.cs','Setup.cs',
                    compiler=extract_compiler(Path(tmp)))
subprocess.run([str(out/'neirocommSetup.exe'),'--self-test'],check=True,timeout=30,
               creationflags=subprocess.CREATE_NO_WINDOW)
print("Setup:",(out/'neirocommSetup.exe').stat().st_size,"bytes")
