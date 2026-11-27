# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['playwright', 'cv2', 'pandas', 'openpyxl', 'tkinter', 'src.network', 'playwright.sync_api', 'PIL._tkinter_finder']
hiddenimports += collect_submodules('src')
hiddenimports += collect_submodules('scripts')


a = Analysis(
    ['/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev/app_launcher.py'],
    pathex=['/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev'],
    binaries=[],
    datas=[('/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev/config', 'config'), ('/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev/data', 'data'), ('/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev/src/browser/template_photo_reference.png', 'src/browser'), ('/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev/src/workflow/ui_map.json', 'src/workflow')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LukeZiggerStudio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='LukeZiggerStudio',
)
app = BUNDLE(
    coll,
    name='LukeZiggerStudio.app',
    icon=None,
    bundle_identifier=None,
)
