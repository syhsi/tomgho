"""
18+ মিডিয়া স্ক্যানার (লোকাল NudeNet মডেল; কোনো API key লাগে না)।

স্ক্যান করে: ছবি, ভিডিও, GIF/অ্যানিমেশন, রাউন্ড ভিডিও (video note), স্টিকার
(স্ট্যাটিক ও ভিডিও; অ্যানিমেটেড TGS স্টিকারের থাম্বনেইল), এবং ছবি/ভিডিও ডকুমেন্ট।
বড় ফাইল (টেলিগ্রাম বট ২০MB-র বেশি নামাতে পারে না) বা ffmpeg সমস্যা হলে থাম্বনেইল স্ক্যান হয়।
"""
import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading

logger = logging.getLogger(__name__)

# ================= সেটিংস (environment variable দিয়ে বদলানো যায়) =================
def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def _env_int(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except ValueError:
        return int(default)


def _env_bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


NSFW_SCORE_THRESHOLD = _env_float("NSFW_SCORE_THRESHOLD", 0.45)
NSFW_BAN_PERMANENT = _env_bool("NSFW_BAN_PERMANENT", True)
NSFW_SCAN_ADMINS = _env_bool("NSFW_SCAN_ADMINS", True)
# ছোট ক্লিপ/স্টিকারে আগে ১–২টা ফ্রেম দেখা হতো; এখন প্রতি ০.৫ সেকেন্ডে একটা (সর্বোচ্চ ২৪টা)
NSFW_VIDEO_MAX_FRAMES = max(1, _env_int("NSFW_VIDEO_MAX_FRAMES", 24))
NSFW_VIDEO_SAMPLE_SECONDS = max(0.2, _env_float("NSFW_VIDEO_SAMPLE_SECONDS", 0.5))
NSFW_MAX_PARALLEL_SCANS = max(1, _env_int("NSFW_MAX_PARALLEL_SCANS", 3))
# স্টিকার/GIF/ভিডিওতে "ঢাকা" (COVERED) শরীরের অংশও ধরা হবে (অ্যানিমে/হেন্টাই ধরার জন্য জরুরি)
NSFW_STRICT_COVERED = _env_bool("NSFW_STRICT_COVERED", True)
NSFW_COVERED_THRESHOLD = _env_float("NSFW_COVERED_THRESHOLD", 0.50)
# ক্যাপশন/ফাইলের নাম/ফরওয়ার্ড-সোর্স/স্টিকার-প্যাকের নামে নিষিদ্ধ শব্দ থাকলে সাথে সাথে ডিলিট
NSFW_KEYWORDS_ENABLED = _env_bool("NSFW_KEYWORDS_ENABLED", True)
# কমা দিয়ে আলাদা করে স্টিকার-প্যাকের নাম দিন; ওই প্যাকের যেকোনো স্টিকার সাথে সাথে ডিলিট হবে
NSFW_BLOCKED_STICKER_SETS = {
    x.strip().lower() for x in os.environ.get("NSFW_BLOCKED_STICKER_SETS", "").split(",") if x.strip()
}
# বট যা যা ডিলিট করেছে/অ্যাডমিন /nsfw দিয়ে চিহ্নিত করেছে, সেগুলো এখানে সেভ থাকে (রিস্টার্টেও মনে থাকে)
NSFW_BLOCKLIST_FILE = os.environ.get("NSFW_BLOCKLIST_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "nsfw_blocklist.json"
)

TELEGRAM_BOT_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # বট এর বেশি বড় ফাইল নামাতে পারে না


def class_thresholds(strict: bool = False):
    """
    প্রতিটি ক্লাসের জন্য আলাদা থ্রেশহোল্ড।
    strict=True: অনেক কম থ্রেশহোল্ড, কারণ কার্টুন/অ্যানিমে/ছোট স্টিকারে NudeNet-এর
    কনফিডেন্স কম আসে — এগুলোই আগে মিস হচ্ছিল।
    """
    t = NSFW_SCORE_THRESHOLD
    if strict:
        return {
            "FEMALE_GENITALIA_EXPOSED": max(0.15, t - 0.30),
            "MALE_GENITALIA_EXPOSED": max(0.15, t - 0.30),
            "ANUS_EXPOSED": max(0.15, t - 0.30),
            "FEMALE_BREAST_EXPOSED": max(0.20, t - 0.25),
            "BUTTOCKS_EXPOSED": max(0.25, t - 0.20),
        }
    return {
        "FEMALE_GENITALIA_EXPOSED": max(0.20, t - 0.15),
        "MALE_GENITALIA_EXPOSED": max(0.20, t - 0.15),
        "ANUS_EXPOSED": max(0.20, t - 0.15),
        "FEMALE_BREAST_EXPOSED": max(0.25, t - 0.05),
        "BUTTOCKS_EXPOSED": max(0.30, t + 0.05),
    }


COVERED_CLASSES = {
    "BUTTOCKS_COVERED",
    "FEMALE_BREAST_COVERED",
    "FEMALE_GENITALIA_COVERED",
    "ANUS_COVERED",
}


def detections_explicit(detections, strict: bool, covered: bool) -> bool:
    """NudeNet-এর ডিটেকশন লিস্ট দেখে সিদ্ধান্ত। covered=True হলে ঢাকা অংশও গোনা হয়।"""
    thresholds = class_thresholds(strict)
    covered_scores = []
    for item in detections or []:
        label = str(item.get("class", "")).upper()
        score = float(item.get("score", 0) or 0)
        limit = thresholds.get(label)
        if limit is not None and score >= limit:
            logger.info("NSFW detected: %s (%.2f >= %.2f)", label, score, limit)
            return True
        if label in COVERED_CLASSES:
            covered_scores.append(score)
    if covered and NSFW_STRICT_COVERED and covered_scores:
        covered_scores.sort(reverse=True)
        top = covered_scores[0]
        top2 = sum(covered_scores[:2]) if len(covered_scores) >= 2 else 0.0
        if top >= NSFW_COVERED_THRESHOLD or top2 >= NSFW_COVERED_THRESHOLD + 0.30:
            logger.info("NSFW detected (covered parts): top=%.2f top2=%.2f", top, top2)
            return True
    return False


# ================= মডেল লোড =================
_detector = None
_detector_lock = threading.Lock()


def get_detector():
    """NudeNet ডিটেক্টর (থ্রেড-সেফ, একবারই লোড হয়)।"""
    global _detector
    if _detector is not None:
        return _detector
    with _detector_lock:
        if _detector is None:
            try:
                from nudenet import NudeDetector
                _detector = NudeDetector()
            except Exception as exc:
                raise RuntimeError(f"NudeNet মডেল লোড হয়নি: {exc}") from exc
    return _detector


# ================= ছবি স্ক্যান =================
def _normalize_to_jpeg(src_path: str, dst_path: str) -> str:
    """যেকোনো ইমেজ (webp/png/jpg...) পড়ে JPEG বানায়, যাতে ডিটেক্টর নিশ্চিতভাবে পড়তে পারে।"""
    try:
        import cv2
        img = cv2.imread(src_path)
        if img is not None:
            cv2.imwrite(dst_path, img)
            return dst_path
    except Exception:
        pass
    try:
        from PIL import Image
        with Image.open(src_path) as im:
            im.convert("RGB").save(dst_path, "JPEG", quality=92)
        return dst_path
    except Exception as exc:
        raise RuntimeError(f"ছবি পড়া যায়নি: {exc}") from exc


def _variant_paths(jpg: str, tmp: str, strict: bool):
    """
    একই ছবির কয়েকটা ভার্সন (মূল, উল্টানো, ক্রপ) ক্রমানুসারে দেয়। মডেল ছবি ছোট (320px) করে
    দেখে, তাই চওড়া/বড় অ্যানিমে ছবিতে ছোট অংশ মিস হয়; ক্রপ করলে ধরা পড়ে।
    জেনারেটর, তাই প্রথম হিটেই বাকি ভার্সন আর বানানো/চালানো হয় না।
    """
    yield jpg
    if not strict:
        return
    try:
        import cv2
        img = cv2.imread(jpg)
        if img is None:
            return
        h, w = img.shape[:2]
        flipped = os.path.join(tmp, "v_flip.jpg")
        cv2.imwrite(flipped, cv2.flip(img, 1))
        yield flipped
        crops = []
        if max(h, w) / max(1, min(h, w)) >= 1.25:
            s = min(h, w)
            if w >= h:
                crops = [img[:, :s], img[:, w - s:]]
            else:
                crops = [img[:s, :], img[h - s:, :]]
        else:
            ch, cw = int(h * 0.65), int(w * 0.65)
            crops = [img[:ch, :cw], img[:ch, w - cw:], img[h - ch:, :cw], img[h - ch:, w - cw:]]
        for i, crop in enumerate(crops):
            if crop is None or crop.size == 0:
                continue
            p = os.path.join(tmp, f"v_crop{i}.jpg")
            cv2.imwrite(p, crop)
            yield p
    except Exception as exc:
        logger.debug("ছবির ভ্যারিয়েন্ট বানানো যায়নি: %s", exc)


def image_is_explicit(path: str, strict: bool = False, covered: bool = False) -> bool:
    detector = get_detector()
    with tempfile.TemporaryDirectory(prefix="tom_img_") as tmp:
        jpg = _normalize_to_jpeg(path, os.path.join(tmp, "img.jpg"))
        for variant in _variant_paths(jpg, tmp, strict):
            detections = detector.detect(variant)
            if detections_explicit(detections, strict, covered):
                return True
    return False


# ================= ভিডিও স্ক্যান =================
def _video_duration(path: str):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=20,
        )
        value = float(out.stdout.strip())
        return value if value > 0 else None
    except Exception:
        return None


def extract_frames(path: str, workdir: str):
    """পুরো ভিডিও জুড়ে সমান দূরত্বে সর্বোচ্চ NSFW_VIDEO_MAX_FRAMES টা ফ্রেম বের করে।"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ভিডিও স্ক্যানের জন্য ffmpeg ইনস্টল নেই")
    interval = NSFW_VIDEO_SAMPLE_SECONDS
    duration = _video_duration(path)
    if duration and duration / interval > NSFW_VIDEO_MAX_FRAMES:
        interval = duration / NSFW_VIDEO_MAX_FRAMES  # লম্বা ভিডিও: শেষ পর্যন্ত ছড়িয়ে নমুনা নেওয়া
    frames_dir = os.path.join(workdir, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", path,
        "-vf", f"fps=1/{interval:.3f}",
        "-frames:v", str(NSFW_VIDEO_MAX_FRAMES),
        "-q:v", "5", os.path.join(frames_dir, "frame_%03d.jpg"),
    ]
    subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=120)
    frames = sorted(
        os.path.join(frames_dir, n) for n in os.listdir(frames_dir)
        if n.lower().endswith(".jpg")
    )
    if not frames:
        # খুব ছোট ক্লিপে fps ফিল্টার কোনো ফ্রেম না দিলে প্রথম ফ্রেমটাই নিন
        single = os.path.join(frames_dir, "frame_001.jpg")
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", path,
             "-frames:v", "1", "-q:v", "5", single],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=60,
        )
        if os.path.exists(single):
            frames = [single]
    if not frames:
        raise RuntimeError("ভিডিও থেকে স্ক্যান করার মতো ফ্রেম পাওয়া যায়নি")
    return frames


def video_is_explicit(path: str, workdir: str) -> bool:
    try:
        frames = extract_frames(path, workdir)
    except Exception as exc:
        logger.warning("ffmpeg দিয়ে ফ্রেম বের হয়নি, OpenCV চেষ্টা হচ্ছে: %s", exc)
        frames = _extract_frames_cv2(path, workdir)
    for frame in frames:
        if image_is_explicit(frame, strict=True, covered=True):
            return True
    return False


def _extract_frames_cv2(path: str, workdir: str):
    """ffmpeg না থাকলে/ফেইল করলে OpenCV দিয়ে ফ্রেম বের করা (mp4/webm/gif)।"""
    import cv2
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError("OpenCV ভিডিও খুলতে পারেনি")
    frames_dir = os.path.join(workdir, "frames_cv2")
    os.makedirs(frames_dir, exist_ok=True)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    n = NSFW_VIDEO_MAX_FRAMES
    if total > 0:
        idxs = sorted({int(i * total / n) for i in range(n)} | {0})
    else:
        idxs = list(range(0, n * 10, 10))
    out = []
    for i in idxs:
        if total > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        fp = os.path.join(frames_dir, f"f_{i:06d}.jpg")
        cv2.imwrite(fp, frame)
        out.append(fp)
    cap.release()
    if not out:
        raise RuntimeError("OpenCV কোনো ফ্রেম পায়নি")
    return out


# ================= মেসেজ থেকে মিডিয়া বাছাই =================
KIND_IMAGE = "image"
KIND_VIDEO = "video"


def _thumb_of(obj):
    return getattr(obj, "thumbnail", None) or getattr(obj, "thumb", None)


def pick_media(message):
    """
    (media_object, kind, thumbnail) রিটার্ন করে, স্ক্যান করার মতো কিছু না থাকলে None।
    media_object = None হতে পারে, তখন শুধু থাম্বনেইল স্ক্যান হবে (অ্যানিমেটেড স্টিকার)।
    """
    if getattr(message, "photo", None):
        return message.photo[-1], KIND_IMAGE, None
    if getattr(message, "video", None):
        return message.video, KIND_VIDEO, _thumb_of(message.video)
    if getattr(message, "animation", None):
        return message.animation, KIND_VIDEO, _thumb_of(message.animation)
    if getattr(message, "video_note", None):
        return message.video_note, KIND_VIDEO, _thumb_of(message.video_note)
    sticker = getattr(message, "sticker", None)
    if sticker:
        if getattr(sticker, "is_animated", False):  # TGS ফরম্যাট ffmpeg পড়তে পারে না
            thumb = _thumb_of(sticker)
            return (None, KIND_IMAGE, thumb) if thumb else None
        if getattr(sticker, "is_video", False):
            return sticker, KIND_VIDEO, _thumb_of(sticker)
        return sticker, KIND_IMAGE, None
    doc = getattr(message, "document", None)
    if doc:
        mime = (doc.mime_type or "").lower()
        if mime == "image/gif" or mime.startswith("video/"):
            return doc, KIND_VIDEO, _thumb_of(doc)
        if mime.startswith("image/"):
            return doc, KIND_IMAGE, _thumb_of(doc)
    return None


# ================= ব্লকলিস্ট (মনে রাখা + কিওয়ার্ড) =================
_LONG_KEYWORDS = [
    "hentai", "hentstick", "porn", "nsfw", "lewd", "nude", "onlyfans", "rule34", "erotic",
    "blowjob", "xvideos", "xnxx", "pornhub", "хентай", "порно", "эротик",
]
_WORD_KEYWORDS = ["sex", "xxx", "r34", "18plus", "boobs", "pussy", "bdsm", "milf"]
_extra = [x.strip().lower() for x in os.environ.get("NSFW_KEYWORDS", "").split(",") if x.strip()]
_LONG_KEYWORDS += [x for x in _extra if len(x) >= 5]
_WORD_KEYWORDS += [x for x in _extra if len(x) < 5]
_SPLIT = re.compile(r"[\W_]+", re.UNICODE)


def text_has_keyword(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    if "18+" in low:
        return True
    compact = _SPLIT.sub("", low)
    if any(k in compact for k in _LONG_KEYWORDS):
        return True
    words = set(_SPLIT.split(low))
    return any(k in words for k in _WORD_KEYWORDS)


_MEDIA_ATTRS = ("photo", "video", "animation", "video_note", "sticker", "document")


def has_media(message) -> bool:
    return any(getattr(message, a, None) for a in _MEDIA_ATTRS)


def media_ids(message):
    """মেসেজের মিডিয়ার file_unique_id লিস্ট (একই ফাইল ফরওয়ার্ড করলেও আইডি একই থাকে)।"""
    ids = []
    photo = getattr(message, "photo", None)
    if photo:
        ids += [p.file_unique_id for p in photo if getattr(p, "file_unique_id", None)]
    for attr in ("video", "animation", "video_note", "sticker", "document"):
        obj = getattr(message, attr, None)
        uid = getattr(obj, "file_unique_id", None) if obj else None
        if uid:
            ids.append(uid)
    return ids


class _BlockStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.ids = set()
        self.sets = set()
        self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.ids = set(data.get("file_unique_ids", []))
            self.sets = {s.lower() for s in data.get("sticker_sets", [])}
        except FileNotFoundError:
            pass
        except Exception as exc:
            logger.warning("ব্লকলিস্ট ফাইল পড়া যায়নি (%s): %s", self.path, exc)

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"file_unique_ids": sorted(self.ids),
                           "sticker_sets": sorted(self.sets)}, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.warning("ব্লকলিস্ট সেভ হয়নি: %s", exc)

    def add(self, ids=(), sets=()):
        with self.lock:
            before = (len(self.ids), len(self.sets))
            self.ids.update(i for i in ids if i)
            self.sets.update(s.lower() for s in sets if s)
            if (len(self.ids), len(self.sets)) != before:
                self._save()

    def remove(self, ids=(), sets=()):
        with self.lock:
            self.ids.difference_update(ids)
            self.sets.difference_update(s.lower() for s in sets if s)
            self._save()


_store = _BlockStore(NSFW_BLOCKLIST_FILE)


def block_media(message, include_sticker_set: bool = False) -> int:
    """এই মেসেজের মিডিয়া (ও চাইলে পুরো স্টিকার-প্যাক) স্থায়ীভাবে ব্লকলিস্টে তোলে।"""
    ids = media_ids(message)
    sets = []
    sticker = getattr(message, "sticker", None)
    if include_sticker_set and sticker and getattr(sticker, "set_name", None):
        sets.append(sticker.set_name)
    _store.add(ids, sets)
    return len(ids) + len(sets)


def unblock_media(message, include_sticker_set: bool = False) -> int:
    ids = media_ids(message)
    sets = []
    sticker = getattr(message, "sticker", None)
    if include_sticker_set and sticker and getattr(sticker, "set_name", None):
        sets.append(sticker.set_name)
    _store.remove(ids, sets)
    return len(ids) + len(sets)


def _origin_names(message):
    out = []
    origin = getattr(message, "forward_origin", None)
    for attr in ("chat", "sender_chat"):
        c = getattr(origin, attr, None) if origin else None
        if c is not None:
            out += [getattr(c, "title", None) or "", getattr(c, "username", None) or ""]
    ffc = getattr(message, "forward_from_chat", None)
    if ffc is not None:
        out += [getattr(ffc, "title", None) or "", getattr(ffc, "username", None) or ""]
    return out


def blocklist_reason(message):
    """আগে থেকে জানা নিষিদ্ধ কিছু হলে কারণ (স্ট্রিং), নাহলে None। কোনো ডাউনলোড লাগে না, তাই তাৎক্ষণিক।"""
    if not has_media(message):
        return None
    ids = media_ids(message)
    if any(i in _store.ids for i in ids):
        return "known-file"
    sticker = getattr(message, "sticker", None)
    if sticker:
        set_name = (getattr(sticker, "set_name", None) or "").lower()
        if set_name and (set_name in NSFW_BLOCKED_STICKER_SETS or set_name in _store.sets):
            return "blocked-sticker-set"
    if NSFW_KEYWORDS_ENABLED:
        texts = [getattr(message, "caption", None) or ""]
        for attr in ("document", "video", "animation"):
            obj = getattr(message, attr, None)
            texts.append(getattr(obj, "file_name", None) or "" if obj else "")
        if sticker:
            texts.append(getattr(sticker, "set_name", None) or "")
        texts += _origin_names(message)
        if any(text_has_keyword(t) for t in texts):
            return "keyword"
    return None


# ================= মূল স্ক্যান ফাংশন =================
_semaphore = None


def _get_semaphore():
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(NSFW_MAX_PARALLEL_SCANS)
    return _semaphore


async def _download(bot, file_obj, dst_path: str):
    last = None
    for attempt in range(3):  # নেটওয়ার্কের সাময়িক সমস্যায় ৩ বার চেষ্টা
        try:
            tg_file = await bot.get_file(file_obj.file_id)
            await tg_file.download_to_drive(custom_path=dst_path)
            return
        except Exception as exc:
            last = exc
            await asyncio.sleep(0.5 * (attempt + 1))
    raise last


async def scan_message(message, bot) -> bool:
    """
    নিষিদ্ধ কনটেন্ট পেলে True; পরিষ্কার হলে False।
    কিছুই যাচাই করা না গেলে RuntimeError (তখন কাউকে ডিলিট/ব্যান করা হয় না)।
    ধরা পড়লে ফাইলের আইডি ব্লকলিস্টে সেভ হয়, তাই একই মিডিয়া আবার এলে সাথে সাথে (ডাউনলোড ছাড়া) ডিলিট।
    """
    reason = blocklist_reason(message)
    if reason:
        logger.info("NSFW blocked without scan (%s)", reason)
        _store.add(media_ids(message))
        return True
    found = await _scan_media(message, bot)
    if found:
        _store.add(media_ids(message))
    return found


async def _scan_media(message, bot) -> bool:
    sticker = getattr(message, "sticker", None)
    picked = pick_media(message)
    if not picked:
        return False
    media, kind, thumb = picked
    strict = True  # অ্যানিমে/কার্টুনের জন্য সব মিডিয়াতেই কড়া থ্রেশহোল্ড + ক্রপ/ফ্লিপ চেক
    # ঢাকা অংশ ধরা শুধু স্টিকার/GIF/ভিডিওতে (সাধারণ ছবিতে সুইমওয়্যার ভুল ধরা পড়বে বলে বন্ধ)
    covered = kind == KIND_VIDEO or sticker is not None

    async with _get_semaphore():
        with tempfile.TemporaryDirectory(prefix="tom_media_scan_") as tmp:
            verified = False
            last_error = None

            # ১) মূল ফাইল স্ক্যান
            size = getattr(media, "file_size", None) if media is not None else None
            if media is not None and not (size and size > TELEGRAM_BOT_DOWNLOAD_LIMIT):
                path = os.path.join(tmp, "incoming.bin")
                try:
                    await _download(bot, media, path)
                    if kind == KIND_VIDEO:
                        found = await asyncio.to_thread(video_is_explicit, path, tmp)
                    else:
                        found = await asyncio.to_thread(image_is_explicit, path, strict, covered)
                    if found:
                        return True
                    verified = True
                except Exception as exc:
                    last_error = exc
                    logger.warning("মূল মিডিয়া স্ক্যান হয়নি, থাম্বনেইল চেষ্টা হবে: %s", exc)
            elif media is not None:
                logger.info("ফাইল ২০MB-র বেশি; শুধু থাম্বনেইল স্ক্যান হবে")

            # ২) থাম্বনেইল স্ক্যান (ভিডিওর কভার, বা মূল ফাইল না নামানো গেলে ব্যাকআপ)
            if thumb is not None:
                thumb_path = os.path.join(tmp, "thumb.bin")
                try:
                    await _download(bot, thumb, thumb_path)
                    if await asyncio.to_thread(image_is_explicit, thumb_path, True, True):
                        return True
                    verified = True
                except Exception as exc:
                    last_error = last_error or exc
                    logger.warning("থাম্বনেইল স্ক্যান হয়নি: %s", exc)

            if not verified:
                raise RuntimeError(f"মিডিয়া যাচাই করা যায়নি: {last_error or 'স্ক্যান করার মতো ফাইল পাওয়া যায়নি'}")
            return False
