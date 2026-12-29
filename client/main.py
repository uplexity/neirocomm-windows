"""Windows lifecycle and native CLI file chooser. The actual UI is the platform."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from PySide6.QtCore import QObject, Signal, QLockFile, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QFileDialog, QMessageBox, QSystemTrayIcon, QMenu)

from app_config import VERSION
from startup import TRAY, WINDOW
from launcher_update import BUNDLED, bundled_hash, digest, upgrade_installed
from host import Host
from native_window import Window, request_focus, self_test as window_test
from vault import Vault


def icon():
    return QIcon(str(Path(__file__).resolve().parent / "installer" / "neirocomm.ico"))


def tray_activation(reason, open_window):
    if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
        open_window()


class Runtime(QObject):
    choose = Signal(str, object)

    def __init__(self, vault):
        super().__init__()
        self.profile = vault.path.parent / "browser"
        self.choose.connect(self.browse)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.url = asyncio.run_coroutine_threadsafe(self.start(vault), self.loop).result(15)
        self.window = Window(self.url,self.browser_fallback)
        self.watch_window = QTimer(self)
        self.watch_window.timeout.connect(self.window.poll)
        self.watch_window.start(250)

    async def start(self, vault):
        self.host = Host(vault, self.choose_cli)
        return await self.host.start()

    async def choose_cli(self, provider):
        future = self.loop.create_future()
        self.choose.emit(provider, future)
        return await future

    def browse(self, provider, future):
        path, _ = QFileDialog.getOpenFileName(None, "Выберите "+provider+".exe", "",
                                              provider+" ("+provider+".exe)")
        self.loop.call_soon_threadsafe(lambda: None if future.done() else future.set_result(path))

    def open(self):
        self.window.open()

    def browser_fallback(self):
        # Preserve access on older Windows installations without WebView2.
        sizing = "--start-maximized" if self.host.engine.state.get("bound") else "--window-size=520,660"
        for product in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            for folder in ("ProgramFiles(x86)", "ProgramFiles"):
                if not os.environ.get(folder):
                    continue
                executable = Path(os.environ[folder])/product
                if executable.is_file():
                    subprocess.Popen([str(executable), "--app="+self.url,sizing,
                        "--user-data-dir="+str(self.profile),"--no-first-run","--no-default-browser-check",
                        "--disable-extensions","--disable-sync","--disable-background-mode"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
        QMessageBox.warning(None,"neirocomm","Установите Microsoft Edge WebView2 или Google Chrome и повторите запуск.")
        QApplication.quit()

    def close(self):
        self.watch_window.stop()
        self.window.close()
        try:
            asyncio.run_coroutine_threadsafe(self.host.close(),self.loop).result(12)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(3)


async def smoke(vault):
    host = Host(vault,None)
    url = await host.start(boot=False)
    try:
        import httpx
        async with httpx.AsyncClient(trust_env=False,follow_redirects=True) as client:
            index = await client.get(url)
            if index.status_code!=200 or "neiro-windows" not in index.text:
                return 6
            import re
            asset = re.search(r'src="(/assets/main-[^"]+\.js)"',index.text)
            if not asset or (await client.get(host.origin+asset[1])).status_code!=200:
                return 7
            blocked = await client.get(host.origin+"/api/windows/session",headers={"Origin":"https://example.com"})
            if blocked.status_code!=403:
                return 8
            return 0
    finally:
        await host.close()


def launch_mode(args):
    # The launcher only passes these flags on Windows sign-in. A shortcut
    # always opens the workspace, even if the client started in the tray.
    return args[0] if len(args) == 1 and args[0] in (TRAY, WINDOW) else None


def install_download():
    # A full EXE opened in Downloads uses its bundled verifier. The verifier
    # only imports a file matching the authorized, signed release descriptor.
    from _neirocomm_build import PERSONAL
    installed = Path(os.environ["LOCALAPPDATA"]) / "neirocomm" / "app" / "versions" / VERSION / "neirocomm.exe"
    if PERSONAL or Path(sys.executable) == installed:
        return None
    if digest(BUNDLED) != bundled_hash():
        return 11
    return subprocess.run([str(BUNDLED), "--package", sys.executable], cwd=BUNDLED.parent,
                          env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT":"1"}).returncode


def main():
    testing = "--self-test" in sys.argv
    if getattr(sys, "frozen", False) and not testing:
        result = install_download()
        if result is not None:
            return result
    if testing:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication([sys.argv[0]])
    app.setWindowIcon(icon())
    if testing:
        if any(icon().pixmap(size, size).isNull() for size in (16, 32, 256)):
            return 9
        if getattr(sys, "frozen", False):
            if not window_test():
                return 10
            if not BUNDLED.is_file() or digest(BUNDLED) != bundled_hash():
                return 11
            import _neirocomm_build as config
            if hasattr(config,"APP_HASH") or hasattr(config,"APP_ID"):
                return 4
            if os.getenv("NEIRO_TEST_PERSONAL", str(config.PERSONAL)) != str(config.PERSONAL):
                return 5
        with tempfile.TemporaryDirectory() as temp:
            vault = Vault(Path(temp))
            vault.save({"session":"offline-test"})
            if vault.load()["session"] != "offline-test" or b"offline-test" in vault.path.read_bytes():
                return 2
            vault.save({})
            return asyncio.run(smoke(vault))
    mode = launch_mode(sys.argv[1:])
    app.setQuitOnLastWindowClosed(False)
    vault = Vault()
    lock = QLockFile(str(vault.path.with_suffix(".lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if mode is None:
            request_focus()
        return 0
    try:
        runtime = Runtime(vault)
    except Exception:
        if mode != TRAY:
            QMessageBox.warning(None,"neirocomm","Не удалось открыть данные профиля Windows.")
        return 1
    app.aboutToQuit.connect(runtime.close)
    tray = QSystemTrayIcon(icon(),app)
    tray.setToolTip("neirocomm")
    menu = QMenu()
    menu.addAction("Открыть neirocomm",runtime.open)
    menu.addAction("Завершить работу",app.quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: tray_activation(reason, runtime.open))
    tray.show()
    if mode != TRAY:
        QTimer.singleShot(0,runtime.open)
    if not upgrade_installed():
        QTimer.singleShot(8000,upgrade_installed)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

