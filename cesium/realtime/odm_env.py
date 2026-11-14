"""Load the installed ODM runtime without changing its environment or source."""
import hashlib
import importlib
import inspect
import os
from pathlib import Path
import sys


class EnvError(RuntimeError):
    pass


def discover_root(explicit=None):
    candidates = [explicit, os.environ.get("ODM_ROOT"), r"C:\ODM",
                  r"D:\opendronemap\odm_win", r"D:\opendronemap\ODM", "/code"]
    for value in candidates:
        if value and (Path(value) / "opendm" / "context.py").is_file():
            return Path(value).resolve()
    raise EnvError("未找到 ODM。请设置 ODM_ROOT 或传入 --odm-root；可安装官方 Windows 安装包到 D:\\opendronemap\\odm_win。")


def bootstrap(odm_root=None):
    root = discover_root(odm_root)
    package = root / "SuperBuild" / "install" / "bin" / "opensfm" / "opensfm"
    if not package.is_dir():
        raise EnvError("找不到 OpenSfM 包，ODM 安装不完整：" + str(package))
    launcher = package.parent / "bin" / "opensfm"
    needs_tcmalloc = launcher.is_file() and "tcmalloc" in launcher.read_text(errors="replace")
    if sys.platform.startswith("linux") and needs_tcmalloc and "tcmalloc" not in os.environ.get("LD_PRELOAD", ""):
        raise EnvError("Linux/Docker 请使用 run_live.sh，启动 Python 前需预加载 tcmalloc。")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        numpy = importlib.import_module("numpy")
        importlib.import_module("opendm.context")
        for name in ("pymap", "pygeometry", "pysfm"):
            importlib.import_module("opensfm." + name)
        modules = {name: importlib.import_module("opensfm." + name) for name in
                   ("features_processing", "matching", "reconstruction", "tracking", "exif", "geo", "geometry", "dataset", "config", "align")}
        required = {
            "features_processing": ["run_features_processing"],
            "matching": ["match_images_with_pairs", "save_matches", "clear_cache"],
            "reconstruction": ["two_view_reconstruction_general", "two_view_reconstruction_rotation_only", "incremental_reconstruction"],
            "tracking": ["load_features", "load_matches", "create_tracks_manager"],
            "exif": ["extract_exif_from_file", "camera_id", "camera_from_exif_metadata"],
            "geometry": ["rotation_from_opk"],
        }
        signatures = {}
        for module, names in required.items():
            for name in names:
                function = getattr(modules[module], name)
                signatures[module + "." + name] = str(inspect.signature(function))
    except Exception as exc:
        raise EnvError("OpenSfM 导入或接口检查失败：%r；请用 run_live.bat 启动，检查 ODM_ROOT、PATH 和安装完整性。" % exc) from exc
    return {
        "odm_root": str(root),
        "odm_version": (root / "VERSION").read_text().strip() if (root / "VERSION").is_file() else "unknown",
        "python": sys.executable,
        "numpy_version": numpy.__version__,
        "opensfm_path": str(package),
        "signatures": signatures,
        "source_sha1": {name: hashlib.sha1((package / (name + ".py")).read_bytes()).hexdigest() for name in modules},
    }


def selftest(odm_root=None):
    import json
    result = bootstrap(odm_root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("SELFTEST OK")
    return result


if __name__ == "__main__":
    try:
        selftest(sys.argv[1] if len(sys.argv) > 1 else None)
    except EnvError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
