#!/usr/bin/env python3
"""去气口核心引擎。

在开源项目 wcy4213/remove-breath-gaps 的 degap.py 基础上扩展：
- 视频文件也能剪（音画同步收紧，不切出爆音）
- 音视频各自编码参数自适应
- 返回结构化结果供 GUI 展示

原理：
1. 用 ffmpeg silencedetect 精确定位每个气口的起止时间点
2. 不对称保留：上一句结束后留 tail，下一句开口前留 pre
3. 用 atrim/trim + concat 精确拼接，剪切点全部落在静音区间内部
"""
import json
import os
import re
import subprocess
import tempfile


AUDIO_CODECS = {
    ".mp3": ["-c:a", "libmp3lame"],
    ".m4a": ["-c:a", "aac"],
    ".aac": ["-c:a", "aac"],
    ".wav": ["-c:a", "pcm_s16le"],
    ".flac": ["-c:a", "flac"],
    ".ogg": ["-c:a", "libvorbis"],
    ".opus": ["-c:a", "libopus"],
}


class EngineError(Exception):
    """给 GUI 看的友好错误。"""


def run(cmd, **kw):
    """跑外部命令，Windows 上彻底隐藏控制台黑框。

    两个手段一起用才稳：
    - creationflags=CREATE_NO_WINDOW：不给子进程分配控制台
    - startupinfo 里 SW_HIDE：万一还是分配了，也强制隐藏窗口
    """
    if os.name == "nt":
        kw.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            kw.setdefault("startupinfo", si)
        except Exception:
            pass
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", **kw)


def probe(path):
    """返回 (时长秒, 比特率, 是否有视频轨, 视频codec, 音频codec, 宽, 高, 帧率)。"""
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration,bit_rate", "-show_entries",
             "stream=codec_type,codec_name,width,height,r_frame_rate",
             "-of", "json", path])
    if r.returncode != 0:
        raise EngineError("读不到这个文件，可能格式不支持或已损坏")
    try:
        info = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise EngineError("ffprobe 输出异常，无法识别该文件")

    duration = float(info.get("format", {}).get("duration") or 0)
    bit_rate = int(info.get("format", {}).get("bit_rate") or 0)
    if duration <= 0:
        raise EngineError("该文件时长为 0，可能不是有效的音视频文件")

    vstream = astream = None
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and vstream is None:
            vstream = s
        elif s.get("codec_type") == "audio" and astream is None:
            astream = s

    if vstream is not None:
        # 去掉封面图那种静态图轨
        if vstream.get("codec_name") in ("mjpeg", "png", "bmp") and \
                not astream:
            vstream = None

    def fps_of(st):
        if not st:
            return ""
        r_f = st.get("r_frame_rate") or ""
        if "/" in r_f:
            num, den = r_f.split("/")
            try:
                return float(num) / float(den) if float(den) else 0.0
            except (ValueError, ZeroDivisionError):
                return 0.0
        try:
            return float(r_f)
        except ValueError:
            return 0.0

    return {
        "duration": duration,
        "bit_rate": bit_rate,
        "has_video": vstream is not None,
        "vcodec": (vstream or {}).get("codec_name", ""),
        "acodec": (astream or {}).get("codec_name", ""),
        "width": (vstream or {}).get("width", 0),
        "height": (vstream or {}).get("height", 0),
        "fps": fps_of(vstream),
        "has_audio": astream is not None,
    }


def detect_silences(path, threshold_db, min_gap):
    """返回 [(起始秒, 结束秒), ...]；末尾静音会并到 total 里由调用方处理。"""
    r = run(["ffmpeg", "-hide_banner", "-i", path, "-af",
             f"silencedetect=noise={threshold_db}dB:d={min_gap}", "-f", "null", "-"])
    pairs, start = [], None
    for m in re.finditer(r"silence_(start|end): ([0-9.]+)", r.stderr):
        if m.group(1) == "start":
            start = float(m.group(2))
        elif start is not None:
            pairs.append((start, float(m.group(2))))
            start = None
    return pairs, start


def plan(src, threshold=-26.0, min_gap=0.2, tail=0.08, pre=0.15):
    """算出要剪的区间和要保留的区间。返回 dict。"""
    info = probe(src)
    total = info["duration"]
    pairs, trailing = detect_silences(src, threshold, min_gap)
    if trailing is not None:
        pairs.append((trailing, total))

    cuts = []
    for s, e in pairs:
        cs = 0.0 if s < 0.05 else s + tail
        ce = total if e > total - 0.05 else e - pre
        if ce - cs > 0.02:
            cuts.append((cs, ce))

    keeps, pos = [], 0.0
    for cs, ce in cuts:
        if cs > pos:
            keeps.append((pos, cs))
        pos = ce
    if pos < total:
        keeps.append((pos, total))

    removed = sum(e - s for s, e in cuts)
    return {
        "info": info,
        "total": total,
        "gap_count": len(pairs),
        "cut_count": len(cuts),
        "removed": removed,
        "new_total": total - removed,
        "cuts": cuts,
        "keeps": keeps,
    }


def _audio_codec_args(out_path, bit_rate):
    ext = os.path.splitext(out_path)[1].lower()
    codec = list(AUDIO_CODECS.get(ext, ["-c:a", "libmp3lame"]))
    if codec[1] in ("libmp3lame", "aac"):
        kbps = max(192, bit_rate // 1000) if bit_rate else 192
        codec += ["-b:a", f"{kbps}k"]
    return codec


def render(src, out_path, plan_data, progress=None):
    """按 plan_data 执行剪切，输出到 out_path。"""
    info = plan_data["info"]
    keeps = plan_data["keeps"]
    if not keeps:
        raise EngineError("没有可保留的片段，无法输出")

    parts = []
    if info["has_video"]:
        # 视频与音频段一一对应，用一条 concat 同时拼接，输出单路视频+音频
        for i, (ks, ke) in enumerate(keeps):
            parts.append(f"[0:v]trim=start={ks:.4f}:end={ke:.4f},"
                         f"setpts=PTS-STARTPTS[v{i}];")
            parts.append(f"[0:a]atrim=start={ks:.4f}:end={ke:.4f},"
                         f"asetpts=PTS-STARTPTS[a{i}];")
        # concat 的输入必须是 视频段1、音频段1、视频段2、音频段2 …… 交错排列
        inter = "".join(f"[v{i}][a{i}]" for i in range(len(keeps)))
        parts.append(f"{inter}concat=n={len(keeps)}:v=1:a=1[out]")
        vmap, amap = "[out]", None
    else:
        for i, (ks, ke) in enumerate(keeps):
            parts.append(f"[0:a]atrim=start={ks:.4f}:end={ke:.4f},"
                         f"asetpts=PTS-STARTPTS[a{i}];")
        acat = "".join(f"[a{i}]" for i in range(len(keeps)))
        parts.append(f"{acat}concat=n={len(keeps)}:v=0:a=1[out]")
        vmap, amap = "[out]", None

    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", src]

    graph = ";".join(p.strip().rstrip(";") for p in parts if p.strip())

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as f:
        f.write(graph)
        script = f.name
    try:
        # ffmpeg 9 移除了 -filter_complex_script，改用 -/filter_complex 读文件；
        # 老版本 ffmpeg 仍认 -filter_complex_script，所以先试新的、失败再退回旧的。
        def _try(args):
            r = run(["ffmpeg", "-hide_banner", "-y", "-i", src] + args)
            return r if r.returncode == 0 else r

        common = []
        if vmap:
            common += ["-map", vmap]
        else:
            common += ["-map", amap]

        if info["has_video"]:
            common += ["-c:v", "libx264", "-preset", "medium", "-crf", "20",
                       "-pix_fmt", "yuv420p"]
            if info["fps"]:
                common += ["-r", f"{info['fps']:.6f}"]
            common += ["-c:a", "aac", "-b:a", "192k"]
        else:
            common += _audio_codec_args(out_path, info["bit_rate"])

        attempts = [
            ["-/filter_complex", script],
            ["-filter_complex_script", script],
            ["-filter_complex", graph],
        ]
        last = None
        for attempt in attempts:
            last = _try(attempt + common + [out_path])
            if last.returncode == 0:
                break
        else:
            tail_err = "\n".join((last.stderr or "").strip().splitlines()[-6:])
            raise EngineError(f"渲染失败：\n{tail_err}")
    finally:
        try:
            os.unlink(script)
        except OSError:
            pass
    return out_path
