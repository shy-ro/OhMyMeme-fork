"""手机 ADB 收藏/公开可读目录与电脑 QQNT 聊天缓存来源（T0 提取流）。"""

import os
import re
import subprocess
import time
from pathlib import Path, PurePosixPath

from . import adb_util
from .qq_labels import label_for
from .qq_market import load_manifest, manifest_pack_id

_QQ_PUBLIC = "Android/data/com.tencent.mobileqq/Tencent"
_FAV_REL = _QQ_PUBLIC + "/QQ_Favorite"
_THUMB_STEM = re.compile(r"_(?:aio|thu|thumb)$", re.I)
_SUBPATH_RE = re.compile(r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")


def _options(context):
    opts = context.options if isinstance(context.options, dict) else {}
    remarks = opts.get("remarks")
    return opts, remarks if isinstance(remarks, dict) else {}


def _image_ext(path):
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return ""
    return adb_util._detect_ext(head) if head else ""


def _make_item(path, remarks, pack_name="", label=None):
    manual = remarks.get(path.name) or remarks.get(path.stem)
    name = (
        manual.strip()[:128]
        if isinstance(manual, str) and manual.strip()
        else (label if label is not None else label_for(path, remarks))
    )
    item = {
        "path": str(path),
        "name": name,
        "source_id": path.stem or path.name,
    }
    if pack_name:
        item["pack_name"] = pack_name
    return item


def _walk_files(root, context):
    for current, dirs, files in os.walk(root, onerror=lambda _e: None):
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d.lower() not in ("thumb", "thumbs")
        )
        for name in sorted(files):
            if context.cancelled():
                return
            if _THUMB_STEM.search(Path(name).stem):
                continue
            yield Path(current) / name


def _market_pack_lookup(root):
    """从已拉取目录的 json 清单构建 pack_id -> (包名, 资源标签) 轻量索引。"""
    packs, labels = {}, {}
    jdir = Path(root) / "json"
    for f in sorted(jdir.glob("*.jtmp")) + sorted(jdir.glob("*.json")):
        try:
            data = load_manifest(f)
            pid = manifest_pack_id(data, f)
            packs[pid] = str(data.get("name") or pid).strip()[:80]
            for im in data["imgs"]:
                if isinstance(im, dict) and im.get("id"):
                    rid = str(im["id"])
                    lbl = str(im.get("name") or "").strip()
                    labels[(pid, rid)] = (
                        lbl[:80]
                        if lbl and not re.fullmatch(r"[0-9a-fA-F]{16,}", lbl)
                        else None
                    )
        except (OSError, ValueError):
            continue

    def lookup(path):
        parts = path.relative_to(root).parts
        pid = parts[0] if parts else ""
        return packs.get(pid, ""), labels.get((pid, path.stem))

    return lookup


def _adb(adb_path, args, timeout=15):
    return adb_util._run_adb(adb_path, args, timeout=timeout)


def _select_device(adb_path):
    r = _adb(adb_path, ["devices", "-l"])
    if r.returncode != 0:
        raise ValueError("ADB 设备检测失败")
    devices = [
        line.split()[0]
        for line in (r.stdout or "").splitlines()[1:]
        if line.strip()
        and not line.startswith("*")
        and len(line.split()) >= 2
        and line.split()[1] == "device"
    ]
    if len(devices) != 1:
        raise ValueError("需要且只能有一台已授权的 ADB 设备在线")
    return devices[0]


def _remote_is_dir(adb_path, serial, remote):
    return (
        _adb(
            adb_path, ["-s", serial, "shell", "test", "-d", remote], timeout=10
        ).returncode
        == 0
    )


def _storage_roots(adb_path, serial):
    roots = ["/storage/emulated/0", "/sdcard"]
    try:
        r = _adb(adb_path, ["-s", serial, "shell", "ls", "/storage/"], timeout=10)
        for name in (r.stdout or "").splitlines():
            name = name.strip().rstrip("/")
            if (
                re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                and name not in ("self", "emulated")
                and not name.startswith(".")
            ):
                cand = "/storage/" + name
                if cand not in roots:
                    roots.append(cand)
    except (OSError, subprocess.SubprocessError):
        pass
    return roots


def _find_remote(adb_path, serial, relative, roots, context):
    for base in roots:
        if context.cancelled():
            return None
        candidate = base.rstrip("/") + "/" + relative
        if _remote_is_dir(adb_path, serial, candidate):
            return candidate
    return None


def _pull_directory(adb_path, serial, remote, dest_dir, context, timeout=90):
    """用 Popen 拉取目录，轮询取消与超时，可及时终止子进程。"""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    log_path = dest_dir / "adb_pull.log"
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            [adb_path, "-s", serial, "pull", remote, str(dest_dir)],
            stdout=logf,
            stderr=logf,
        )
        try:
            while proc.poll() is None:
                if context.cancelled():
                    proc.kill()
                    raise _CancelledPull()
                if time.monotonic() > deadline:
                    proc.kill()
                    raise TimeoutError("ADB 拉取超时")
                time.sleep(0.2)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
    try:
        log_path.unlink()
    except OSError:
        pass
    local = dest_dir / PurePosixPath(remote).name
    if local.is_dir():
        return local
    raise FileNotFoundError("ADB 拉取完成但未找到目录")


class _CancelledPull(Exception):
    pass


def _market_subpath(value):
    text = str(value or "").strip().strip("/").replace("\\", "/")
    prefix = _QQ_PUBLIC + "/"
    if text.startswith(prefix):
        text = text[len(prefix) :]
    if not _SUBPATH_RE.fullmatch(text) or text.startswith("QQ_Favorite"):
        return None
    return text


def iter_mobile(context):
    """手机 ADB 来源：配置或设备异常直接抛错标记任务失败，逐项流式产出。"""
    opts, remarks = _options(context)
    want_fav = bool(opts.get("mobile_favorites", True))
    want_market = bool(opts.get("mobile_market", False))
    if not (want_fav or want_market):
        raise ValueError("未选择手机提取范围")
    subpath = None
    if want_market:
        subpath = _market_subpath(opts.get("mobile_market_subpath"))
        if not subpath:
            raise ValueError(
                "手机套装目录必须是 Tencent 下的公开子路径（如指定商城目录名）"
            )
    adb_path = adb_util.detect_adb()
    if not adb_path:
        raise ValueError("未检测到 ADB，请先安装 platform-tools 或配置路径")
    serial = _select_device(adb_path)
    roots = _storage_roots(adb_path, serial)
    try:
        pulled = []
        if want_fav:
            remote = _find_remote(adb_path, serial, _FAV_REL, roots, context)
            if not remote:
                context.warning("未找到手机 QQ_Favorite 目录")
            else:
                local = _pull_directory(
                    adb_path, serial, remote, Path(context.temp_dir) / "fav", context
                )
                pulled.append((local, None))
        if want_market and subpath and not context.cancelled():
            remote = _find_remote(
                adb_path, serial, _QQ_PUBLIC + "/" + subpath, roots, context
            )
            if not remote:
                context.warning("未找到指定的手机可读套装目录")
            else:
                local = _pull_directory(
                    adb_path, serial, remote, Path(context.temp_dir) / "market", context
                )
                pulled.append((local, _market_pack_lookup(local)))
        entries = []
        for local, lookup in pulled:
            for p in _walk_files(local, context):
                if _image_ext(p):
                    pack_name, label = lookup(p) if lookup else ("", None)
                    entries.append((p, pack_name, label))
        if not entries:
            if not context.cancelled():
                raise ValueError("手机端未找到可提取的明文表情图片")
            return
        context.set_total(len(entries))
        for p, pack_name, label in entries:
            if context.cancelled():
                return
            yield _make_item(p, remarks, pack_name, label)
    except _CancelledPull:
        return


def _emoji_root(opts):
    account = str(opts.get("account") or "").strip()
    if not account or account in (".", "..") or any(c in account for c in "/\\\x00"):
        raise ValueError("QQ 账号无效")
    raw = str(opts.get("userdata_path") or "").strip()
    if not raw:
        raise ValueError("缺少 userdata_path")
    root = Path(raw).expanduser() / account / "nt_qq" / "nt_data" / "Emoji"
    if not root.is_dir():
        raise ValueError(f"未找到 QQNT Emoji 目录：{root}")
    return root


def iter_received(context):
    """电脑端聊天接收原图及可选零散商城明文图，流式产出。"""
    opts, remarks = _options(context)
    want_orig = bool(opts.get("received_originals", True))
    want_market = bool(opts.get("received_market_plain", False))
    if not (want_orig or want_market):
        raise ValueError("未选择聊天缓存提取范围")
    root = _emoji_root(opts)
    paths = []
    if want_orig:
        recv = root / "emoji-recv"
        if recv.is_dir():
            for month in sorted(
                (p for p in recv.iterdir() if p.is_dir()), key=lambda p: p.name
            ):
                ori = month / "Ori"
                if ori.is_dir():
                    paths.extend(p for p in _walk_files(ori, context) if _image_ext(p))
    if want_market and not context.cancelled():
        market = root / "marketface"
        if market.is_dir():
            covered = {"json"}
            jdir = market / "json"
            for f in list(jdir.glob("*.jtmp")) + list(jdir.glob("*.json")):
                covered.add(f.stem.lower())
                try:
                    m = load_manifest(f)
                    covered.add(str(m.get("id", "")).lower())
                except (OSError, ValueError):
                    continue
            for path in _walk_files(market, context):
                rel = path.relative_to(market)
                if rel.parts and rel.parts[0].lower() in covered:
                    continue
                if path.suffix.lower() not in (".jtmp", ".json") and _image_ext(path):
                    paths.append(path)
    context.set_total(len(paths))
    for p in paths:
        if context.cancelled():
            return
        yield _make_item(p, remarks)
