# Owner-only entry point. Credentials and the writable account DB are never resources.
import runpy
import sys
from pathlib import Path
from PyInstaller.compat import is_win
from PyInstaller.config import CONF
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
sys.path.insert(0, str(root / 'src'))
from rpg_vkr.resources import REQUIRED_RESOURCES, resource_path
helper = runpy.run_path(str(root / 'scripts/release_tools.py'))
licenses = helper['prepare_licenses'](Path(CONF['workpath']) / 'licenses')
profile = helper['prepare_release_profile'](Path(CONF['workpath']) / 'release-profile.json')
resources = [(str(resource_path(p)), str(Path(p).parent)) for p in REQUIRED_RESOURCES]
for name in ('manifest.json', 'cards.sqlite3'):
    path = root / 'data/corpus_knowledge' / name
    if path.is_file():
        resources.append((str(path), 'data/corpus_knowledge'))

a = Analysis(
    [str(root / 'scripts/run_console.py')], pathex=[str(root / 'src'), str(root)],
    binaries=[], datas=[*resources, (str(profile), '.'),
        ('D:/NCFU_Training/tools/cloudflared-2026.11.2/cloudflared.exe', 'tools'),
        ('build/release-input/cloudflared-LICENSE', 'licenses/cloudflared'),
        (str(root / 'server/ssh_host_keys/pinggy-known-hosts'), 'tools'),
        (str(root / 'LICENSES_AND_ATTRIBUTIONS.md'), '.'), *licenses],
    hiddenimports=collect_submodules('rpg_vkr') + collect_submodules('server'),
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=['tkinter', 'pytest', 'ruff', 'PyInstaller', 'training', 'torch',
              'transformers', 'peft', 'bitsandbytes'], noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='consoleDND',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    icon=str(root / 'src/rpg_vkr/ui/assets/DND-NCFU.ico'),
    version=helper['version_resource']() if is_win else None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='consoleDND')
