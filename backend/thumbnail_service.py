import os
import io
import time
import uuid
import hashlib
import threading
from typing import Optional
from PIL import Image, ImageOps, ImageDraw

try:
    from .app_paths import get_data_dir
except ImportError:
    from app_paths import get_data_dir

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
THUMBS_DIR = os.path.join(get_data_dir(), ".thumbs_cache")
os.makedirs(THUMBS_DIR, exist_ok=True)

MAX_CACHE_FILES = 2000
MAX_CACHE_BYTES = 100 * 1024 * 1024  # 100 MB
_PRUNE_INTERVAL_SEC = 60.0
_prune_lock = threading.Lock()
_last_prune_time = 0.0

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

try:
    import rawpy
    HAS_RAWPY = True
except ImportError:
    HAS_RAWPY = False

try:
    import cv2
    HAS_CV2 = True
except ImportError:
    HAS_CV2 = False


def get_cache_path(file_path: str, st: Optional[os.stat_result] = None) -> str:
    """Generates a stable cache filename based on normalized file path, mtime, and size."""
    norm = os.path.normcase(os.path.normpath(os.path.abspath(file_path)))
    if st is None:
        st = os.stat(file_path)
    key = f"{norm}_{st.st_mtime_ns}_{st.st_size}".encode("utf-8")
    h = hashlib.md5(key).hexdigest()
    return os.path.join(THUMBS_DIR, f"{h}.jpg")


def _get_placeholder_path(file_path: str, file_size: int) -> str:
    """
    Separate cache path for non-error placeholder badges (e.g. mock sparse files).
    Never collides with `get_cache_path()`, so real thumbnails are never blocked by placeholders.
    """
    ext = os.path.splitext(file_path)[1].upper()
    fname = os.path.basename(file_path)
    key = f"placeholder_{ext}_{fname}_{file_size}".encode("utf-8")
    h = hashlib.md5(key).hexdigest()
    return os.path.join(THUMBS_DIR, f"ph_{h}.jpg")


def _save_jpeg_atomic(im: Image.Image, target_path: str, quality: int = 75, optimize: bool = True) -> str:
    """Writes JPEG to a unique sibling temp file and atomically promotes it via os.replace()."""
    os.makedirs(THUMBS_DIR, exist_ok=True)
    tmp_path = f"{target_path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        im.save(tmp_path, "JPEG", quality=quality, optimize=optimize)
        os.replace(tmp_path, target_path)
        _maybe_prune_cache()
        return target_path
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _maybe_prune_cache(force: bool = False):
    """Prunes oldest cached thumbnails when count or total size exceeds bounds."""
    global _last_prune_time
    now = time.time()
    if not force and (now - _last_prune_time < _PRUNE_INTERVAL_SEC):
        return
    if not _prune_lock.acquire(blocking=False):
        return
    try:
        _last_prune_time = now
        entries = []
        total_bytes = 0
        with os.scandir(THUMBS_DIR) as it:
            for entry in it:
                if not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                # Clean stale temp files older than 5 minutes
                if entry.name.endswith(".tmp"):
                    if now - st.st_mtime > 300:
                        try:
                            os.remove(entry.path)
                        except OSError:
                            pass
                    continue
                if entry.name.endswith(".jpg"):
                    entries.append((st.st_mtime, st.st_size, entry.path))
                    total_bytes += st.st_size

        if len(entries) <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
            return

        # Oldest mtime first
        entries.sort(key=lambda x: x[0])
        count = len(entries)
        for _, sz, path in entries:
            if count <= MAX_CACHE_FILES and total_bytes <= MAX_CACHE_BYTES:
                break
            try:
                os.remove(path)
                count -= 1
                total_bytes -= sz
            except OSError:
                continue
    except OSError:
        pass
    finally:
        _prune_lock.release()


def create_placeholder_thumbnail(file_path: str, file_size: int) -> str:
    """
    Creates a dark-themed placeholder thumbnail for readable files without embedded previews
    (e.g. mock sparse files). Stored under `ph_*.jpg` so it never shadows `cache_path`.
    """
    ph_path = _get_placeholder_path(file_path, file_size)
    if os.path.isfile(ph_path):
        return ph_path

    ext = os.path.splitext(file_path)[1].upper()
    fname = os.path.basename(file_path)

    im = Image.new("RGB", (360, 240), color=(14, 17, 24))
    draw = ImageDraw.Draw(im)

    if ext in [".MP4", ".MOV", ".MTS", ".M2TS", ".MXF", ".M4V", ".AVI", ".MKV", ".INSV", ".360", ".BRAW", ".CRM"]:
        badge_color = (244, 63, 94)
        type_label = "VIDEO"
    elif ext in [".WAV", ".MP3", ".M4A", ".AAC", ".FLAC"]:
        badge_color = (245, 158, 11)
        type_label = "AUDIO"
    elif ext in [".JPG", ".JPEG", ".PNG", ".TIF", ".TIFF", ".WEBP"]:
        badge_color = (16, 185, 129)
        type_label = "IMAGE"
    elif ext in [".HIF", ".HEIF", ".HEIC"]:
        badge_color = (16, 185, 129)
        type_label = "HEIF"
    else:
        badge_color = (6, 182, 212)
        type_label = "RAW"

    draw.rectangle([0, 0, 360, 4], fill=badge_color)
    draw.rectangle([20, 25, 340, 215], fill=(20, 24, 34), outline=(39, 45, 62))
    draw.rectangle([35, 45, 115, 75], fill=badge_color)
    draw.text((45, 52), ext[1:7] if len(ext) > 1 else type_label, fill=(10, 12, 16))

    display_name = fname if len(fname) <= 22 else fname[:19] + "..."
    draw.text((35, 95), display_name, fill=(245, 245, 250))
    draw.text((35, 125), f"Format: {type_label}", fill=(140, 145, 160))

    size_mb = file_size / (1024 * 1024)
    draw.text((35, 155), f"Size: {size_mb:.1f} MB", fill=(100, 110, 130))

    return _save_jpeg_atomic(im, ph_path, quality=80, optimize=False)


def _extract_jpeg_from_buffer(buf: bytes, cache_path: str) -> Optional[str]:
    """Scans a byte buffer for embedded JPEG SOI..EOI preview segments and saves the best one."""
    soi_indices = []
    pos = 0
    while True:
        idx = buf.find(b"\xff\xd8\xff", pos)
        if idx == -1:
            break
        soi_indices.append(idx)
        pos = idx + 3

    if not soi_indices:
        return None

    candidates = []
    for soi in soi_indices:
        eoi = buf.find(b"\xff\xd9", soi + 3)
        if eoi != -1:
            seg_len = (eoi + 2) - soi
            if seg_len >= 8192:  # At least 8 KB preview
                candidates.append((seg_len, soi, eoi + 2))

    # Largest complete embedded preview first
    candidates.sort(key=lambda c: c[0], reverse=True)

    for _, soi, end in candidates:
        try:
            with Image.open(io.BytesIO(buf[soi:end])) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((360, 270), Image.Resampling.LANCZOS)
                im = im.convert("RGB")
                return _save_jpeg_atomic(im, cache_path)
        except Exception:
            continue
    return None


def _is_reparse_or_symlink(path: str) -> bool:
    if os.path.islink(path):
        return True
    if os.name == "nt":
        try:
            import stat as stat_mod
            reparse_attr = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            return bool(getattr(os.lstat(path), "st_file_attributes", 0) & reparse_attr)
        except OSError:
            return False
    return False


def _extract_raw_exif_or_preview(file_path: str, cache_path: str) -> Optional[str]:
    """
    Extracts embedded EXIF/TIFF preview from RAW files using small bounded reads
    (512 KB initial window, expanding to at most 2 MB only if needed) instead of reading 16 MB.
    """
    # 1. Try Pillow TIFF/EXIF IFD thumbnail/preview first (minimal seeks, no multi-MB read)
    try:
        file_size = os.path.getsize(file_path)
        with Image.open(file_path) as im:
            exif = im.getexif()
            # Tag 513 = JPEGInterchangeFormat, Tag 514 = JPEGInterchangeFormatLength
            for ifd_id in (0x8769, 0x0001):
                try:
                    ifd = exif.get_ifd(ifd_id)
                except Exception:
                    ifd = {}
                offset = ifd.get(513) or exif.get(513)
                length = ifd.get(514) or exif.get(514)
                if (
                    isinstance(offset, int)
                    and isinstance(length, int)
                    and offset >= 0
                    and 4096 <= length <= 8 * 1024 * 1024
                    and offset + length <= file_size
                ):
                    with open(file_path, "rb") as rf:
                        rf.seek(offset)
                        jbytes = rf.read(length)
                    with Image.open(io.BytesIO(jbytes)) as pim:
                        pim = ImageOps.exif_transpose(pim)
                        pim.thumbnail((360, 270), Image.Resampling.LANCZOS)
                        pim = pim.convert("RGB")
                        return _save_jpeg_atomic(pim, cache_path)
    except Exception:
        pass

    # 2. Progressive small-buffer SOI/EOI scan: 512 KB first, 2 MB fallback
    with open(file_path, "rb") as f:
        small_buf = f.read(512 * 1024)
        res = _extract_jpeg_from_buffer(small_buf, cache_path)
        if res:
            return res

        # Only read up to 2 MB total if 512 KB did not contain a complete preview
        rest = f.read(1536 * 1024)
        if rest:
            res = _extract_jpeg_from_buffer(small_buf + rest, cache_path)
            if res:
                return res

    return None


def generate_thumbnail(file_path: str) -> Optional[str]:
    """
    Generates a low-res JPEG thumbnail for photos, camera RAW files, and videos.
    - Writes atomically via temp file + os.replace().
    - Never permanently caches fallback placeholders on transient read/OS errors.
    """
    try:
        st = os.stat(file_path)
    except OSError:
        return None

    if not os.path.isfile(file_path) or st.st_size <= 0:
        return None

    cache_path = get_cache_path(file_path, st)
    if os.path.isfile(cache_path):
        return cache_path

    # Verify source is actually readable right now; abort on transient I/O errors without caching placeholder
    try:
        with open(file_path, "rb") as probe:
            probe.read(64)
    except OSError:
        return None

    ext = os.path.splitext(file_path)[1].lower()

    # 1. Standard Images and HEIF (.JPG, .JPEG, .PNG, .TIF, .TIFF, .WEBP, .HIF, .HEIF, .HEIC)
    if ext in [".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".hif", ".heif", ".heic"]:
        try:
            with Image.open(file_path) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((360, 270), Image.Resampling.LANCZOS)
                im = im.convert("RGB")
                return _save_jpeg_atomic(im, cache_path)
        except OSError as e:
            # Pillow raises UnidentifiedImageError (subclass of OSError) for mock/corrupt headers,
            # vs PermissionError/FileNotFoundError/errno-backed OSError for transient disk errors.
            if getattr(e, "errno", None) is not None:
                return None
        except Exception:
            pass

    # 2. Camera RAW Files (.RAF, .CR3, .CR2, .CRW, .ARW, .SR2, .NEF, .NRW, .DNG, .ORF, .RW2, .PEF, .SRW)
    if ext in [".raf", ".cr3", ".cr2", ".crw", ".arw", ".sr2", ".nef", ".nrw", ".dng", ".orf", ".rw2", ".pef", ".srw"]:
        if HAS_RAWPY:
            try:
                with rawpy.imread(file_path) as raw:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        with Image.open(io.BytesIO(thumb.data)) as im:
                            im = ImageOps.exif_transpose(im)
                            im.thumbnail((360, 270), Image.Resampling.LANCZOS)
                            im = im.convert("RGB")
                            return _save_jpeg_atomic(im, cache_path)
                    elif thumb.format == rawpy.ThumbFormat.BITMAP:
                        im = Image.fromarray(thumb.data)
                        im.thumbnail((360, 270), Image.Resampling.LANCZOS)
                        im = im.convert("RGB")
                        return _save_jpeg_atomic(im, cache_path)
            except Exception:
                pass

        try:
            res = _extract_raw_exif_or_preview(file_path, cache_path)
            if res:
                return res
        except OSError as e:
            if getattr(e, "errno", None) is not None:
                return None
        except Exception:
            pass

    # 3. Video Files (.MP4, .MOV, .MTS, .M2TS, .MXF, .M4V, .AVI, .MKV, .INSV, .360, .BRAW, .CRM)
    if ext in [".mp4", ".mov", ".mts", ".m2ts", ".mxf", ".m4v", ".avi", ".mkv", ".insv", ".360", ".braw", ".crm"]:
        stem = os.path.splitext(os.path.basename(file_path))[0]
        dir_name = os.path.dirname(file_path)
        folder_name = os.path.basename(dir_name)
        companion_candidates = [
            os.path.join(dir_name, "THMBNL", f"{stem}T01.JPG"),
            os.path.join(dir_name, "THMBNL", f"{stem}T01.jpg"),
            os.path.join(dir_name, "..", "THMBNL", f"{stem}T01.JPG"),
            os.path.join(dir_name, "..", "THMBNL", f"{stem}T01.jpg"),
            os.path.join(dir_name, "..", "..", "MISC", "THM", folder_name, f"{stem}.THM"),
            os.path.join(dir_name, "..", "..", "MISC", "THM", folder_name, f"{stem}.thm"),
            os.path.join(dir_name, "..", "..", "MISC", "THM", folder_name, f"{stem}.SCR"),
            os.path.join(dir_name, "..", "..", "MISC", "THM", folder_name, f"{stem}.scr"),
            os.path.join(dir_name, f"{stem}T01.JPG"),
            os.path.join(dir_name, f"{stem}T01.jpg"),
            os.path.join(dir_name, f"{stem}.JPG"),
            os.path.join(dir_name, f"{stem}.jpg"),
        ]
        src_drive = os.path.splitdrive(os.path.abspath(file_path))[0].lower()
        for comp_path in companion_candidates:
            norm_comp = os.path.normpath(os.path.abspath(comp_path))
            if os.path.splitdrive(norm_comp)[0].lower() != src_drive:
                continue
            if _is_reparse_or_symlink(norm_comp):
                continue
            try:
                if os.path.isfile(norm_comp) and os.path.getsize(norm_comp) > 0:
                    with Image.open(norm_comp) as im:
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail((360, 270), Image.Resampling.LANCZOS)
                        im = im.convert("RGB")
                        return _save_jpeg_atomic(im, cache_path)
            except Exception:
                continue

        if HAS_CV2:
            cap = None
            try:
                cap = cv2.VideoCapture(file_path)
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_POS_MSEC, 1000)
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ret, frame = cap.read()

                    if ret and frame is not None:
                        h, w = frame.shape[:2]
                        scale = min(360.0 / w, 270.0 / h)
                        new_w, new_h = max(1, int(w * scale)), max(1, int(h * scale))
                        resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
                        rgb_frame = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
                        im = Image.fromarray(rgb_frame)
                        return _save_jpeg_atomic(im, cache_path)
            except Exception:
                pass
            finally:
                if cap is not None:
                    cap.release()

    # 4. Fallback for readable files lacking decodable preview headers (e.g. mock sparse files):
    # Saved to a separate ph_*.jpg file so `cache_path` is never poisoned.
    try:
        if not os.path.isfile(file_path):
            return None
        return create_placeholder_thumbnail(file_path, st.st_size)
    except Exception:
        return None
