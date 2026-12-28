"""Build the native host. Only the build machine needs the SDK and Roslyn."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parent
PACKAGES={
    'webview2': ('microsoft.web.webview2','1.0.4443.33','a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b'),
    'roslyn': ('microsoft.net.compilers.toolset','4.12.0','fe24ef31a6ffcb7c49383d2fd362763dee291ad9b9d98cc0c19ef80203b99ebc'),
}

def package(key):
    name,version,expected=PACKAGES[key]
    directory=os.environ.get('NEIRO_BUILD_PACKAGES')
    if directory:
        data=(Path(directory)/(key+'.nupkg')).read_bytes()
    else:
        url=f'https://api.nuget.org/v3-flatcontainer/{name}/{version}/{name}.{version}.nupkg'
        with urllib.request.urlopen(url,timeout=120) as request:
            data=request.read(64000000)
    if hashlib.sha256(data).hexdigest()!=expected:
        raise ValueError('Unexpected package digest: '+name)
    return ZipFile(BytesIO(data))

def extract_compiler(directory):
    with package('roslyn') as z:
        for f in z.namelist():
            if f.startswith('tasks/net472/') and f.count('/')==2 and not f.endswith('/'):
                (directory/Path(f).name).write_bytes(z.read(f))
    return directory/'csc.exe'

def build(out):
    out.mkdir(exist_ok=True,parents=True)
    with package('webview2') as z:
        for filename in ('lib/net462/Microsoft.Web.WebView2.Core.dll',
                         'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                         'runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt'):
            (out/Path(filename).name).write_bytes(z.read(filename))
    with tempfile.TemporaryDirectory() as tmp:
        compiler=Path(tmp)
        csc=extract_compiler(compiler)
        exe=out/'neirocommWindow.exe'
        manifest=compiler/'window.manifest'
        manifest.write_bytes((ROOT.parent/'installer/app.manifest').read_bytes().replace(b'neirocomm.Setup',b'neirocomm.Window'))
        subprocess.run([str(csc),'/nologo','/utf8output','/codepage:65001','/optimize+',
                        '/platform:x64','/target:winexe','/deterministic+','/out:'+str(exe),
                        '/win32manifest:'+str(manifest),'/win32icon:../installer/neirocomm.ico',
                        '/r:'+str(out/'Microsoft.Web.WebView2.Core.dll'),'/r:'+str(out/'Microsoft.Web.WebView2.WinForms.dll'),
                        '/r:System.Windows.Forms.dll','/r:System.Drawing.dll','Window.cs'],cwd=ROOT,check=True)
        subprocess.run([str(exe),'--self-test'],creationflags=subprocess.CREATE_NO_WINDOW,timeout=20,check=True)

if __name__=='__main__':
    build(Path(sys.argv[1]).resolve() if len(sys.argv)>1 else ROOT.parent/'release/window')
