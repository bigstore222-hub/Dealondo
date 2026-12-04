"""
ig_motion.py — 인스타 캐러셀 '움직이는 표지' 영상 만들기 (시험용, 2026-12-01)

ig_card.html 표지 카드에 CSS 애니메이션을 입혀, 크로미움에서 시간을 한 프레임씩 멈춰 가며 찍은 뒤
ffmpeg 로 MP4(1080×1350, 30fps, H.264, 무음 AAC)로 묶는다. 사람 손 없이 Actions 에서도 돈다.
12/01부터 ig_post 가 캐러셀 첫 장으로 쓴다(IG_MOTION=0 이면 끔). 영상이 실패하면 정지 표지로 다시 올린다.
ffmpeg 가 없으면(Actions 러너 등) imageio-ffmpeg 를 설치해 그 안의 ffmpeg 를 쓴다.

사용: python ig_motion.py [--out 경로.mp4] [--hours 48]
"""
from __future__ import annotations
import argparse, datetime as dt, html, os, shutil, subprocess, sys, tempfile
from pathlib import Path

import ig_post as P

FPS = 30
SECONDS = 6.0

MOTION_CSS = """
<style>
@keyframes fadeUp{from{opacity:0;transform:translateY(46px)}to{opacity:1;transform:none}}
@keyframes fade{from{opacity:0}to{opacity:1}}
@keyframes slideIn{from{opacity:0;transform:translateX(120px)}to{opacity:1;transform:none}}
@keyframes pop{0%{transform:scale(.6);opacity:0}60%{transform:scale(1.12);opacity:1}100%{transform:scale(1)}}
@keyframes fill{from{width:0}to{width:100%}}
@keyframes glow{0%,100%{filter:brightness(1)}50%{filter:brightness(1.35)}}
.k{animation:fade .5s ease-out both}
h1 .ln{display:block;animation:fadeUp .7s cubic-bezier(.2,.8,.2,1) both}
h1 .ln:nth-child(1){animation-delay:.25s} h1 .ln:nth-child(2){animation-delay:.5s}
h1 .ln:nth-child(3){animation-delay:.75s}
h1 em{display:inline-block;animation:pop .6s ease-out 1.15s both,glow 1.6s ease-in-out 2s 2}
.sub{animation:fade .6s ease-out 1.6s both}
.list{border-top-color:transparent!important;position:relative}
.list:before{content:"";position:absolute;top:-2px;left:0;height:2px;background:#333849;animation:fill .6s ease-out 1.9s both}
.li{animation:slideIn .55s cubic-bezier(.2,.8,.2,1) both}
.temp{position:absolute;top:0;left:0;height:12px;background:linear-gradient(90deg,#F28C28,#F5C542);
      animation:fill 5.4s linear .2s both}
body{position:relative}
</style>
"""


def _hook_lines(now: dt.datetime, n: int) -> str:
    """표지 훅(ig_post.cover_hook)을 줄마다 나타나는 애니메이션 줄로 (12/04)."""
    import ig_post
    return "".join(f'<span class="ln">{x}</span>' for x in ig_post.cover_hook(now, n)[0].split("<br>"))


def cover_motion_body(picks: list, now: dt.datetime) -> str:
    li = "".join(
        f'<div class="li" style="animation-delay:{2.0 + i * 0.28:.2f}s"><b>{i + 1}</b>'
        f'{html.escape(str(f["brand"] or d.get("brand") or ""))}'
        f'<small><span class="cnt" data-to="{int(f["pct"] or 0)}" data-at="{2.2 + i * 0.28:.2f}">0</span>% 할인</small></div>'
        for i, (d, f) in enumerate(picks))
    return (f'<div class="temp"></div>'
            f'<div class="k">딜온도 · 오늘의 직구 판정<span>{now:%Y.%m.%d}</span></div>'
            f'<h1>{_hook_lines(now, len(picks))}</h1>'
            f'<div class="sub">관부가세 없는 가격대 · 알려진 브랜드 · 40% 이상 할인만 골랐어요.</div>'
            f'<div class="list">{li}</div>')


SEEK_JS = """(t) => {
  document.getAnimations().forEach(a => { a.pause(); a.currentTime = t * 1000; });
  document.querySelectorAll('.cnt').forEach(el => {
    const to = +el.dataset.to, at = +el.dataset.at, k = Math.min(1, Math.max(0, (t - at) / 0.8));
    el.textContent = Math.round(to * (1 - Math.pow(1 - k, 3)));
  });
}"""


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "imageio-ffmpeg"], check=True)
        import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def render_cover_video(picks: list, now: dt.datetime, out: Path, seconds: float = SECONDS) -> Path:
    from playwright.sync_api import sync_playwright
    tpl = P.TEMPLATE.read_text(encoding="utf-8")
    page_html = tpl.replace("</head>", MOTION_CSS + "</head>").replace("{{BODY}}", cover_motion_body(picks, now))
    tmp = Path(tempfile.mkdtemp(prefix="igmotion_"))
    src = tmp / "cover.html"
    src.write_text(page_html, encoding="utf-8")
    n = int(round(seconds * FPS))
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        pg.goto(src.as_uri())
        pg.wait_for_timeout(400)                      # 글꼴 로딩
        for i in range(n):
            pg.evaluate(SEEK_JS, i / FPS)
            pg.screenshot(path=str(tmp / f"f{i:04d}.jpg"), type="jpeg", quality=92)
        b.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".tmp.mp4")
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(tmp / "f%04d.jpg"),
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-shortest",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(part)]
    subprocess.run(cmd, check=True)
    os.replace(part, out)
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(P.OUT_DIR / "preview" / "cover_motion.mp4"))
    ap.add_argument("--hours", type=float, default=None)
    a = ap.parse_args()
    if a.hours:
        P.SEEN_HOURS = a.hours
    now = P.now_kst()
    picks = P.pick({}, P.N_DEALS, now)
    if len(picks) < P.MIN_DEALS:
        print("조건 맞는 딜이 부족해요.")
        return 1
    print(render_cover_video(picks, now, Path(a.out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
