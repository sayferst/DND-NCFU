import os
import runpy
from pathlib import Path
from PyInstaller.config import CONF

root = Path(SPECPATH)
helper = runpy.run_path(str(root / 'scripts/release_tools.py'))
licenses = helper['prepare_licenses'](Path(CONF['workpath']) / 'licenses')
assets = root / 'src/rpg_vkr/ui/assets'
resources = [(str(p), str(Path('rpg_vkr/ui/assets') / p.relative_to(assets).parent))
             for p in assets.rglob('*') if p.suffix.lower() in {'.png', '.ico', '.wav'}]
profile = os.environ['DND_HOSTED_PROFILE']
a = Analysis([str(root / 'scripts/run_hosted_game.py')], pathex=[str(root / 'src')],
    binaries=[], datas=[*resources, (profile, '.'),
       (str(root / 'LICENSES_AND_ATTRIBUTIONS.md'), '.'), *licenses],
    hiddenimports=[], hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'pytest', 'ruff', 'PyInstaller', 'training', 'torch',
              'transformers', 'peft', 'bitsandbytes', 'server'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='DND-NCFU',
    debug=False, strip=False, upx=False, console=False,
    icon=str(assets / 'DND-NCFU.ico'))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='DND-NCFU')
