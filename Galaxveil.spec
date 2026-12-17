# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('web', 'web'), ('assets/app.ico', 'assets'), ('sources/relays.json', 'sources')],
    hiddenimports=['sources.server'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'torchaudio', 'torchvision', 'funasr', 'pandas', 'scipy', 'matplotlib', 'sklearn', 'sympy', 'numba', 'llvmlite', 'PyQt5', 'PyQt6', 'gi', 'tkinter', 'pygame', 'IPython', 'jupyter', 'notebook', 'pytest', 'yaml', 'sphinx', 'cryptography', 'setuptools', 'charset_normalizer', 'markupsafe'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Galaxveil',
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
    icon=['assets/app.ico'],
    contents_directory='.',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Galaxveil',
)
