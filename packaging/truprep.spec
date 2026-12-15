# PyInstaller: pyinstaller packaging/truprep.spec  →  dist/truprep/truprep.exe
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

hidden = collect_submodules("trimesh") + collect_submodules("truprep")
datas = [("../truprep/app/static", "truprep/app/static")] + collect_data_files("trimesh")

a = Analysis(["../run_truprep.py"], pathex=[".."], datas=datas, hiddenimports=hidden,
             excludes=["matplotlib", "tkinter", "PyQt5", "PySide6", "IPython", "pytest"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="truprep", console=False,
          icon=None, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="truprep", upx=False)
