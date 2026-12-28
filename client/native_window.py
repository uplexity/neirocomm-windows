"""The local page runs in our own Windows window. Only its bootstrap URL crosses the pipe."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess

ROOT=Path(__file__).resolve().parent
EXE=ROOT/"window"/"neirocommWindow.exe"

def wake_event():
    # Local\ is scoped to the current interactive Windows session. A signal
    # can only request focus; no remote commands or data are accepted.
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.CreateEventW.argtypes=(ctypes.c_void_p,wintypes.BOOL,wintypes.BOOL,wintypes.LPCWSTR)
    kernel.CreateEventW.restype=wintypes.HANDLE
    kernel.SetEvent.argtypes=(wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes=(wintypes.HANDLE,wintypes.DWORD)
    kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
    handle=kernel.CreateEventW(None,False,False,r"Local\neirocomm.ShowWindow")
    return kernel,handle

def request_focus():
    kernel,handle=wake_event()
    if handle:
        kernel.SetEvent(handle)
        kernel.CloseHandle(handle)

def self_test():
    return EXE.is_file() and subprocess.run([str(EXE),"--self-test"],cwd=EXE.parent,
        timeout=20,creationflags=subprocess.CREATE_NO_WINDOW).returncode==0

class Window:
    def __init__(self,url,fallback):
        self.url=url
        self.fallback=fallback
        self.process=None
        self.kernel,self.wake=wake_event()

    def open(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.stdin.write(b"focus\n")
                return
            except OSError:
                self.stop_process()
        try:
            self.process=subprocess.Popen([str(EXE)],cwd=EXE.parent,bufsize=0,stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            self.process.stdin.write((self.url+"\n").encode("ascii"))
        except OSError:
            self.stop_process()
            self.fallback()

    def poll(self):
        if self.process is not None:
            result=self.process.poll()
            if result is not None:
                self.stop_process()
                if result!=0:
                    self.fallback()
        if self.wake and self.kernel.WaitForSingleObject(self.wake,0)==0:
            self.open()

    def stop_process(self):
        child,self.process=self.process,None
        if child is None:
            return
        try:
            child.stdin.close()
            child.wait(timeout=4)
        except (OSError,subprocess.TimeoutExpired):
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)

    def close(self):
        if self.wake:
            self.kernel.CloseHandle(self.wake)
            self.wake=None
        self.stop_process()
