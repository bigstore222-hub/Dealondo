"""
shorts.py — 오늘의 딜 1개로 유튜브 쇼츠(9:16, 나레이션) 만들기 → 공개 업로드(+인스타 릴스) → 텔레그램 알림.

역할 나눔(제안서 P2): 딜 고르기·문장·숫자는 코드, 음성은 Google Cloud TTS, 받아쓰기 대조는 Whisper,
합성은 ffmpeg, 업로드는 YouTube Data API. 사람은 스튜디오에서 보고 '공개'로 바꾼다.

안전장치
  · 숫자 게이트: 대본·자막·제목·설명의 숫자가 전부 딜 원본(facts·도착가·상품명)에서 나온 값인지 검사. 하나라도 어긋나면 폐기.
  · 받아쓰기 대조: TTS 음성을 Whisper 로 다시 받아 적어, 대본의 숫자가 모두 들렸는지 확인. 빠지면 폐기.
  · 업로드는 바로 공개(12/12 사용자 결정). 막는 장치는 숫자 게이트와 받아쓰기 대조다.
  · 같은 딜은 30일 안에 다시 만들지 않는다. 조건 맞는 딜이 없으면 만들지 않는다.

필요한 비밀값(없으면 그 단계를 건너뛴다 — 시험 실행)
  GCP_TTS_KEY            Google Cloud 서비스 계정 JSON(Text-to-Speech API 사용 설정). 없으면 무음 미리보기만
  YT_CLIENT_ID · YT_CLIENT_SECRET · YT_REFRESH_TOKEN   tools/youtube_auth.py 로 받는다. 없으면 업로드 안 함
  TELEGRAM_BOT_TOKEN · TELEGRAM_CHAT_ID

실행: python shorts.py --deals ../deals.json --state ../.shorts/state.json --out ../out
"""
from __future__ import annotations
import argparse, base64, datetime as dt, html, json, os, re, shutil, subprocess, tempfile, wave
from pathlib import Path
from urllib.parse import quote
import urllib.request

import deal_writer as W

KST = W.KST
TEMPLATE = Path(__file__).with_name("shorts_card.html")
MIN_PCT = 30
REPEAT_DAYS = 30
GAP_SEC = 0.08                    # 말 주고받는 사이(길면 낭독처럼 들린다)
TAIL_SEC = 0.6                    # 마지막 장면 여유
VOICE = os.environ.get("SHORTS_VOICE") or "ko-KR-Chirp3-HD-Charon"     # 답하는 쪽(남)
ASK_VOICE = "ko-KR-Chirp3-HD-Aoede"                                    # 묻는 쪽(여)
RATE = float(os.environ.get("SHORTS_RATE") or 1.08)
BGM = Path(__file__).with_name("shorts_bgm.mp3")     # 있으면 깔고, 없으면 목소리만
BGM_VOLUME = 0.07
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"


# ── 딜 고르기 ─────────────────────────────────────────────────────────────────
# 계절: 우선 품목군은 앞에 세우고, 철 지난 품목군(겨울의 샌들·여름의 아우터)은 아예 뺀다. 봄·가을은 따로 가리지 않는다.
SEASON_GROUPS = {
    "winter": ({"outer", "knit", "boot", "bag", "acc"}, {"sandal"}),
    "summer": ({"sandal", "top", "bottom", "dress", "eyewear"}, {"outer", "knit", "boot"}),
}
DROP_PCT = 20            # 직전 관측 가격보다 이만큼(%) 내린 딜을 먼저 고른다(추가 할인)
SIMILAR_RECENT = 3       # 최근 올린 이만큼과 브랜드·품목군이 겹치면 뒤로 민다(알고리즘이 한쪽만 밀어주는 걸 피함)


def season_groups(now: dt.datetime) -> tuple[set, set]:
    m = now.astimezone(KST).month
    if m in (11, 12, 1, 2):
        return SEASON_GROUPS["winter"]
    return SEASON_GROUPS["summer"] if m in (6, 7, 8) else (set(), set())


def product_key(d: dict) -> str:
    """같은 상품이면 딜 번호가 달라도(출처·색상) 같은 값. 모델 코드가 없으면 영문 상품명."""
    return str(d.get("model_code") or re.sub(r"[^a-z0-9]+", " ", (d.get("title") or "").lower()).strip())


def ident(d: dict, f: dict) -> dict:
    return {"brand": f["brand"], "group": W.group(f), "key": product_key(d)}


def fresh_drop(d: dict, now: dt.datetime) -> bool:
    """추가 하락 DROP_PCT% 이상인가. 조건은 보드 histChip 과 같고, 24시간 넘게 못 본 딜은 뺀다."""
    h = [x for x in d.get("history") or [] if x[1] and x[1] > 0]
    cur = d.get("price_current")
    if (len(h) < 3 or not cur or h[-1][1] != cur or d.get("stock_status") == "out_of_stock"
            or d.get("watch_price") is not None or re.search(r"세일\s*공지", d.get("title") or "")):
        return False
    if d.get("last_seen") and now - dt.datetime.fromisoformat(d["last_seen"].replace("Z", "+00:00")) > dt.timedelta(hours=24):
        return False
    prev = next((p for _, p in reversed(h) if p != cur), None)
    return bool(prev) and round((1 - cur / prev) * 100) >= DROP_PCT


def candidates(board: dict, made: dict, now: dt.datetime) -> list[tuple[dict, dict]]:
    fx = board.get("fx_usd_krw")
    prefer, avoid = season_groups(now)
    done = [v for v in made.values() if isinstance(v, dict)]
    seen = {v["key"] for v in done if v.get("key")}
    recent = [v for v in done if v.get("status") == "uploaded"][-SIMILAR_RECENT:]
    brands, groups = {v.get("brand") for v in recent} - {None, ""}, {v.get("group") for v in recent[-2:]} - {None, "etc"}
    out = []
    for d in board.get("deals") or []:
        if not d.get("v2_publish") or not d.get("image") or d.get("id") in made or product_key(d) in seen:
            continue
        f = W.facts(d, fx, now)
        g = W.group(f)
        if g in avoid or W.problems(f) or (f["pct"] or 0) < MIN_PCT:
            continue
        if not (d.get("total_krw_min") or f["krw_eff"]):
            continue
        similar = f["brand"] in brands or g in groups
        out.append(((similar, not fresh_drop(d, now), g not in prefer, -(d.get("score") or 0), -(f["pct"] or 0)), d, f))
    out.sort(key=lambda x: x[0])
    return [(d, f) for _, d, f in out]


# ── 대본 (숫자는 facts 값만) ────────────────────────────────────────────────────
def usd_spoken(v: float) -> str:
    d, c = f"{v:,.2f}".split(".")            # '55.2달러' 는 TTS 가 뭉개 읽는다(12/12 실측) → 센트로 말한다
    return f"{d}달러" + (f" {int(c)}센트" if int(c) else "")


def won_plain(v: float) -> str:
    return W.won(v).removeprefix("약 ")


def landed(d: dict, f: dict) -> tuple[float | None, float | None]:
    lo, hi = d.get("total_krw_min"), d.get("total_krw_max")
    if lo:
        return lo, (hi if hi and won_plain(hi) != won_plain(lo) else None)
    return None, None


# 도입부·결론 여러 벌 — 매번 같은 틀이면 유튜브가 '템플릿 양산'으로 본다. (자막, 대본) 이고 숫자는 자리표시자로만.
INTRO_CHEAPER = [
    ("{name}\n국내보다 {diff} 넘게 싸다고?", "야, 잠깐만. {name}, 국내보다 {diff} 넘게 싸대. 이거 진짜야?"),
    ("국내가랑 {diff} 넘게 차이?\n{name}", "너 {name} 봤어? 국내보다 {diff} 넘게 싸게 떴어."),
    ("{name}\n국내에서 사면 손해?", "{name}, 국내에서 사기 전에 잠깐. 직구가 {diff} 넘게 싸대."),
    ("{diff} 넘게 아낀다고?\n{name}", "{diff} 넘게 아낄 수 있다는데? {name} 얘기야."),
]
INTRO_PCT = [
    ("{name}\n{pct}% 할인 실화야?", "야, 잠깐만. {name}, {pct}% 할인이래. 이거 실화야?"),
    ("{pct}% 내려간\n{name}", "너 {name} 봤어? {pct}% 할인으로 떴어."),
    ("{name}\n지금 사도 될까?", "{name}, {pct}% 할인이라는데, 지금 사도 될까?"),
    ("{pct}% 할인\n숨은 비용은?", "{pct}% 할인은 좋은데, {name}, 숨은 비용 있는 거 아냐?"),
]
OUTRO_BUY = [      # q → a
    [("오케이, 링크 어디 있어?", "오, 괜찮은데? 링크 어디 있어?"), ("설명란! 가격은 금방 바뀌어", "설명란에. 가격 금방 바뀌니까 꼭 확인하고 사.")],
    [("그럼 지금 사면 돼?", "그럼 지금 바로 사면 돼?"), ("결제 전에 가격부터 확인", "결제 전에 가격부터 다시 봐. 링크는 설명란에 있어.")],
    [("뭘 확인해야 해?", "사기 전에 뭘 확인해야 해?"), ("옵션·재고 먼저\n링크는 설명란", "옵션이랑 재고부터 봐. 링크는 설명란에 있어.")],
]
OUTRO_PASS = [     # a → q
    [("솔직히 국내가 더 나아\n국내 최저 약 {kr}", "근데 솔직히 말하면, 국내 최저가가 약 {kr}이야. 이건 국내가 나아."), ("아, 그럼 패스!", "아, 뭐야. 그럼 패스!")],
    [("잠깐, 국내 최저 약 {kr}\n직구가 더 비싸", "잠깐, 국내에선 약 {kr}부터 팔아. 직구가 더 비싸."), ("국내에서 사야겠다", "그럼 국내에서 사야겠다.")],
    [("결론: 직구는 비추\n국내 최저 약 {kr}", "결론은, 직구 비추. 국내 최저가가 약 {kr}이거든."), ("할인율만 보면 안 되네", "할인율만 보고 사면 안 되겠네.")],
]


def script(d: dict, f: dict, turn: int = 0) -> list[tuple[str, str, str]]:
    """장면마다 (화면 자막, 읽을 대본, 화자). 친구 둘이 주고받는 말투. 'q'=솔깃해서 따져 묻는 친구, 'a'=아는 친구.
    단점을 먼저 꺼낸다(12/13 사용자 결정). 자막은 눈으로 보는 표기($), 대본은 귀로 듣는 표기(달러·센트).
    직접 사 본 척하는 말은 넣지 않는다. turn 은 도입부·결론 벌 번호(날짜를 넣으면 어제와 겹치지 않는다)."""
    name = " ".join(x for x in (f["brand"], f["item"]) if x)
    lo, hi = landed(d, f)
    top = hi or lo or f["krw_eff"]
    cheaper = bool(f["kr"] and top and f["kr"] - top >= 10_000)
    pool = INTRO_CHEAPER if cheaper else INTRO_PCT      # 첫 3초: 국내가 대비 차이가 있으면 그것부터
    words = {"name": name, "pct": f["pct"], "diff": won_plain(f["kr"] - top) if cheaper else ""}
    cap, say = (t.format(**words) for t in pool[turn % len(pool)])
    s = [(cap, say, "q")]
    if f["was"]:
        s.append((f"어, {W.usd(f['was'])} → {W.usd(f['now'])}",
                  f"어, 맞아. 정가 {usd_spoken(f['was'])}짜리가, 지금 {usd_spoken(f['now'])}.", "a"))
    else:
        s.append((f"어, 지금 {W.usd(f['now'])}", f"어, 맞아. 지금 {usd_spoken(f['now'])}야.", "a"))
    # 15~18초 목표: 장면마다 2~3초. 배송비·관부가세 문답을 한 쌍으로 합친다(12/16 YouTube 분석: 22초는 길다)
    duty_say = f"{f['limit']}달러 {'이하라서 관부가세는 없어' if f['free'] else '넘어서 관부가세는 붙어'}"
    if lo:
        rng = f"{won_plain(lo).removesuffix(' 원')} ~ {won_plain(hi)}" if hi else won_plain(lo)
        said = f"{won_plain(lo)}에서 {won_plain(hi)} 사이" if hi else f"{won_plain(lo)} 정도"
        s.append(("배대지 배송비는\n따로 붙지 않아?", "근데 배대지 배송비는 따로 붙잖아?", "q"))
        s.append((f"배송비까지 약 {rng}", f"맞아. 배송비까지 넣으면 약 {said}. {duty_say}.", "a"))
    else:
        s.append(("관부가세까지\n하면 얼마야?", "관부가세까지 하면 얼마야?", "q"))
        s.append((f"관부가세까지 약 {won_plain(f['krw_eff'])}",
                  f"약 {won_plain(f['krw_eff'])}이야. {duty_say}.", "a"))
    worse = bool(f["kr"] and top and not cheaper and (lo or top) > f["kr"])
    pool, who = (OUTRO_PASS, "aq") if worse else (OUTRO_BUY, "qa")
    kr = won_plain(f["kr"]) if worse else ""
    s += [(cap.format(kr=kr), say.format(kr=kr), w) for (cap, say), w in zip(pool[turn % len(pool)], who)]
    if not worse:      # 마지막 장면에 댓글 유도(반응 신호 0 이었다). 자막만, 읽지는 않는다
        s[-1] = (s[-1][0] + "\n살까, 패스? 댓글로!", *s[-1][1:])
    return s


def meta(d: dict, f: dict, caps: list[str], now: dt.datetime) -> tuple[str, str]:
    name = " ".join(x for x in (f["brand"], f["item"]) if x)
    lo, hi = landed(d, f)
    land = won_plain(lo or f["krw_eff"])
    # 피드에선 앞 몇 글자만 보인다 → 도착가·할인율을 맨 앞에, 긴 상품명은 뒤에서 잘리게 한다
    head, tag = f"한국 도착가 약 {land} · {f['pct']}% 할인", " #shorts"
    title = re.sub(r"[<>]", "", f"{head} · {name}"[:100 - len(tag)].rstrip(" ·") + tag)
    link = d.get("buy_url") or d.get("url")
    lines = [*(c.replace("\n", " · ") for c in caps), ""]
    top = hi or lo or f["krw_eff"]
    if f["kr"] and top:                    # 고른 이유: 제휴 여부가 아니라 국내가 대비 가격차 (값은 facts 에서만)
        lines += [f"선정 기준: 국내 최저가 약 {won_plain(f['kr'])} 대비 한국 도착가 약 {won_plain(top)}", ""]
    lines.append(f"상품 링크: {link}")
    if d.get("buy_url") and d.get("buy_url") != d.get("url"):
        lines.append("이 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.")
    lines += [f"가격·재고는 {now.astimezone(KST):%m/%d %H시} 기준이며 수시로 바뀝니다. 배대지 배송비는 무게에 따라 달라집니다.",
              "", "#해외직구 #직구 #핫딜 #딜온도"]
    return title, re.sub(r"[<>]", "", "\n".join(lines))[:4900]


def reel_caption(title: str, desc: str) -> str:
    """인스타 캡션: 상품 링크 줄은 빼고(프로필 안내도 넣지 않음), 제휴면 광고 표시를 맨 앞에 둔다."""
    lines = desc.split("\n")
    ad = [x for x in lines if "제휴 링크" in x]
    body = [x for x in lines if x not in ad and not x.startswith("상품 링크:")]
    head = ["[광고] 구매 링크는 제휴 링크로, 구매 시 일정액의 수수료를 제공받습니다.", ""] if ad else []
    return "\n".join(head + [title.removesuffix(" #shorts") + " · 미국 직구", "저장해 두고, 필요한 분께 공유해 주세요.", ""] + body)[:2200]


def post_reel(path: Path, title: str, desc: str) -> None:
    """유튜브에 올린 뒤 같은 영상을 릴스로. 켜기는 캐러셀과 같은 IG_POSTS=1. 실패해도 유튜브 결과는 그대로."""
    if not (os.environ.get("IG_POSTS") == "1" and os.environ.get("IG_ACCESS_TOKEN") and os.environ.get("IG_USER_ID")):
        return
    try:
        import ig_api as IG
        tok = os.environ["IG_ACCESS_TOKEN"]
        mid = IG.post_reel(os.environ["IG_USER_ID"], tok, path, reel_caption(title, desc))
        _tg(f"📸 [릴스] 인스타에도 올렸어요\n{IG.permalink(mid, tok)}")
    except Exception as e:
        _tg(f"🔴 [릴스] 인스타 게시 실패(유튜브는 올라감) — {type(e).__name__}: {html.escape(str(e)[:300])}")


# ── 숫자 읽기 ─────────────────────────────────────────────────────────────────
UNIT = {"억": 10 ** 8, "만": 10 ** 4, "천": 10 ** 3, "백": 100, "십": 10}
NUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(억|만|천|백)?")
URL_RE = re.compile(r"https?://\S+")


CENT_RE = re.compile(r"(\d[\d,]*)\s*달러\s*(\d{1,2})\s*센트")


def numbers(text: str) -> list[float]:
    """'14만 9천 원'→149000, '99.99달러'→99.99, '80%'→80. 이어지는 큰 단위→작은 단위는 한 수로 합친다."""
    text = URL_RE.sub(" ", text)
    text = CENT_RE.sub(lambda m: f"{m[1]}.{int(m[2]):02d}달러", text)     # '55달러 20센트' → 55.2
    out, cur, last_unit, last_end = [], None, None, -1
    for m in NUM_RE.finditer(text):
        v = float(m.group(1).replace(",", ""))
        u = m.group(2)
        val = v * UNIT[u] if u else v
        # '14만 9천' 처럼 작은 단위가 이어지거나, 받아쓰기의 '5만 2000' 처럼 단위 없는 작은 수가 이어지면 합친다
        if (cur is not None and last_unit and text[last_end:m.start()].strip() == ""
                and (UNIT[u] < UNIT[last_unit] if u else val < UNIT[last_unit])):
            cur += val
        else:
            if cur is not None:
                out.append(round(cur, 2))
            cur = val
        last_unit, last_end = u, m.end()
    if cur is not None:
        out.append(round(cur, 2))
    return out


_HDIGIT = dict(zip("일이삼사오육칠팔구", range(1, 10)))
_SUFFIX = re.compile(r"(달러|원|퍼센트|프로|에서|이에요|예요|이라|이고|보다|까지|으로|로|이|가|은|는|을|를|도|만에)$")


def hangul_number(word: str) -> float | None:
    """'구십구'→99, '십사만구천'→149000. 숫자 글자만으로 된 단어만 읽는다."""
    if not word or any(c not in _HDIGIT and c not in UNIT for c in word):
        return None
    total = section = digit = 0
    for c in word:
        if c in _HDIGIT:
            digit = _HDIGIT[c]
        elif c in ("만", "억"):
            total += (section + digit or 1) * UNIT[c]
            section = digit = 0
        else:
            section += (digit or 1) * UNIT[c]
            digit = 0
    return float(total + section + digit)


# Whisper 가 '80센트'를 '80cm'·'80센치'로 받아 적는다(12/14 실측 → 멀쩡한 영상 폐기). 받아쓰기에만 적용.
HEARD_CENT_RE = re.compile(r"(\d\s*달러\s*\d{1,2})\s*(?:cm|센치|센티|쎈트)", re.I)


# '10만 1천'은 '10만일 천원'으로 적기도 한다(12/23 실측). 단위 사이의 한글 숫자를 아라비아 숫자로.
HEARD_DIGIT_RE = re.compile(r"(?<=[억만천백])\s*([일이삼사오육칠팔구])\s*(?=[천백십])")


def heard_numbers(transcript: str) -> list[float]:
    got = numbers(HEARD_DIGIT_RE.sub(lambda m: f" {_HDIGIT[m[1]]}", HEARD_CENT_RE.sub(r"\1센트", transcript)))
    for w in re.findall(r"[가-힣]+", transcript):
        prev = None
        while prev != w:                      # 조사·단위를 여러 겹 떼어 낸다
            prev, w = w, _SUFFIX.sub("", w)
        v = hangul_number(w) if len(w) >= 2 else None
        if v is not None:
            got.append(v)
    return got


# ── 숫자 게이트 ───────────────────────────────────────────────────────────────
def won_value(v: float) -> float:
    return float(round(v / 10000) * 10000 if v >= 1_000_000 else round(v / 1000) * 1000)


def allowed_numbers(d: dict, f: dict) -> set[float]:
    """대본과 따로, 딜 원본 값에서 허용 숫자를 다시 만든다."""
    ok = {f["pct"], f["now"], f["was"], f["limit"]}
    lo, hi = d.get("total_krw_min"), d.get("total_krw_max")
    for v in (lo, hi, f["krw_eff"], f["kr"]):
        if v:
            ok.add(won_value(v))
    top = hi or lo or f["krw_eff"]
    if f["kr"] and top:
        ok.add(won_value(f["kr"] - top))
    for s in (d.get("title") or "", d.get("brand") or "", f["item"] or "", f["brand"] or ""):
        ok.update(numbers(s))                 # 상품명 속 숫자(모델명·사이즈)
    return {round(float(v), 2) for v in ok if v}


DATE_RE = re.compile(r"\d{1,2}/\d{1,2}(?: \d{1,2}시)?")


def gate(texts: list[str], allowed: set[float]) -> list[float]:
    """허용되지 않은 숫자 목록(비어 있으면 통과). '12/10 23시' 같은 기준 시각 표기는 뺀다."""
    return [n for t in texts for n in numbers(DATE_RE.sub(" ", URL_RE.sub(" ", t))) if n not in allowed]   # 링크 먼저: 주소 속 2/92 가 날짜로 잘리면 뒷자리가 남는다


def missing_in_transcript(sents: list[str], transcript: str) -> list[float]:
    heard = heard_numbers(transcript)
    need = [n for s in sents for n in numbers(s)]
    return [n for n in need if not any(abs(n - h) < 0.01 for h in heard)]


# ── 음성 ─────────────────────────────────────────────────────────────────────
def tts(text: str, out: Path, voice: str = VOICE, rate: float = RATE) -> None:
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    cred = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GCP_TTS_KEY"]), scopes=["https://www.googleapis.com/auth/cloud-platform"])
    body = {"input": {"text": text}, "voice": {"languageCode": "ko-KR", "name": voice},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000, "speakingRate": rate}}
    r = AuthorizedSession(cred).post("https://texttospeech.googleapis.com/v1/text:synthesize", json=body, timeout=60)
    if not r.ok:                                # 본문에 이유가 있다(API 미사용·결제 미연결 등)
        raise RuntimeError(f"TTS {r.status_code}: {r.text[:200]}")
    out.write_bytes(base64.b64decode(r.json()["audioContent"]))     # LINEAR16 은 WAV 머리글이 붙어 온다


def trim_silence(src: Path, out: Path) -> None:
    """TTS 가 앞뒤에 붙인 무음을 자른다. 장면 길이를 재기 전에 잘라야 자막 싱크가 그대로 맞는다."""
    edge = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03"
    subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                    "-af", f"{edge},areverse,{edge},areverse", "-c:a", "pcm_s16le", str(out)], check=True)


def join_wavs(parts: list[Path], out: Path) -> list[float]:
    """문장 음성을 쉼을 넣어 이어 붙이고, 장면별 길이(초)를 돌려준다."""
    durs = []
    with wave.open(str(parts[0])) as w0:
        params = w0.getparams()
    gap = b"\x00" * int(params.framerate * GAP_SEC) * params.sampwidth * params.nchannels
    with wave.open(str(out), "wb") as o:
        o.setparams(params)
        for p in parts:
            with wave.open(str(p)) as w:
                o.writeframes(w.readframes(w.getnframes()))
                durs.append(w.getnframes() / w.getframerate() + GAP_SEC)
            o.writeframes(gap)
    durs[-1] += TAIL_SEC
    return durs


def transcribe(wav: Path) -> str:
    from faster_whisper import WhisperModel
    m = WhisperModel(os.environ.get("SHORTS_WHISPER_MODEL") or "small", device="cpu", compute_type="int8")
    segs, _ = m.transcribe(str(wav), language="ko", beam_size=5)
    return " ".join(s.text for s in segs)


# ── 화면 ─────────────────────────────────────────────────────────────────────
def card_fields(d: dict, f: dict, now: dt.datetime) -> dict:
    """첫 프레임에서 가장 크게 보일 것: 할인율(PCT)과 한국 도착가(LAND). 범위는 아래 작은 줄(RANGE)."""
    lo, hi = landed(d, f)
    if lo:
        label, land = "배대지 배송비 포함 한국 도착가", f"약 {won_plain(lo)}"
        rng = f"도착가 범위 약 {won_plain(lo).removesuffix(' 원')} ~ {won_plain(hi)}" if hi else ""
    else:
        label, land, rng = "관부가세 포함 한국 도착가", W.won(f["krw_eff"]), ""
    duty = (f"{f['limit']}달러 이하 · 관부가세 없음" if f["free"] else f"{f['limit']}달러 초과 · 관부가세 포함")
    if f["kr"]:
        duty += f" · 국내 최저 약 {won_plain(f['kr'])}"
    return {"DATE": f"{now.astimezone(KST):%m/%d %H시}", "BRAND": f["brand"], "ITEM": f["item"] or f["title"],
            "WAS": W.usd(f["was"]) if f["was"] else "", "NOW": W.usd(f["now"]),
            "PCT": f"-{f['pct']}%", "LAND_LABEL": label, "LAND": land, "RANGE": rng, "DUTY": duty}


def page(fields: dict, thumb: str, caption: str, step: int, total: int, who: str) -> str:
    esc = {k: html.escape(str(v)) for k, v in fields.items()}
    esc["WAS"] = f"<s>{esc['WAS']}</s>" if esc["WAS"] else ""
    esc["THUMB"] = html.escape(quote(thumb, safe=":/?&=%#,+;@~"))
    esc["CAPTION"] = html.escape(caption)
    esc["WHO"] = who
    esc["STEP"] = "".join('<i class="on"></i>' if i <= step else "<i></i>" for i in range(total))
    out = TEMPLATE.read_text(encoding="utf-8")
    for k, v in esc.items():
        out = out.replace("{{" + k + "}}", v)
    return out


def hook_page(fields: dict, thumb: str) -> str:
    """인스타 릴스 첫 장면: 상품 사진과 '정가 → 현재가'만. 숫자는 card_fields 값(게이트를 이미 통과)."""
    e = lambda s: html.escape(str(s))
    src = html.escape(quote(thumb, safe=":/?&=%#,+;@~"))
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{width:1080px;height:1920px;background:#1C1F2B;color:#F4F1EC;font-family:"Noto Sans CJK KR","Noto Sans KR",sans-serif;
display:flex;flex-direction:column;align-items:center;justify-content:center;gap:48px;text-align:center}}
.img{{width:920px;height:920px;border-radius:40px;background:#fff center/contain no-repeat url('{src}')}}
.b{{font-size:64px;font-weight:700}} .was{{font-size:110px;color:#8A8F9E;text-decoration:line-through}}
.now{{font-size:220px;font-weight:900;color:#F5C542;line-height:1}}
</style></head><body><div class="img"></div><div class="b">{e(fields["BRAND"])}</div>
<div class="was">{e(fields["WAS"])}</div><div class="now">{e(fields["NOW"])}</div></body></html>"""


def render(d: dict, f: dict, caps: list[str], whos: list[str], durs: list[float], wav: Path | None,
           out: Path, now: dt.datetime, ig_out: Path | None = None) -> Path:
    from playwright.sync_api import sync_playwright
    tmp = Path(tempfile.mkdtemp(prefix="shorts_"))
    fields = card_fields(d, f, now)
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1920})
        for i, s in enumerate(caps):
            src = tmp / f"s{i}.html"
            src.write_text(page(fields, d["image"], s, i, len(caps), whos[i]), encoding="utf-8")
            pg.goto(src.as_uri(), wait_until="networkidle", timeout=30000)
            pg.screenshot(path=str(tmp / f"s{i}.png"))
        hook = None
        if ig_out and fields["WAS"]:            # 정가가 없으면 가격 반전이 없다 → 원래 영상
            try:
                (tmp / "hook.html").write_text(hook_page(fields, d["image"]), encoding="utf-8")
                pg.goto((tmp / "hook.html").as_uri(), wait_until="networkidle", timeout=30000)
                pg.screenshot(path=str(tmp / "hook.png"))
                hook = tmp / "hook.png"
            except Exception as e:
                print("[릴스] 첫 장면 만들기 실패 — 원래 영상으로:", repr(e)[:200])
        b.close()
    pngs = [tmp / f"s{i}.png" for i in range(len(caps))]
    bgm = BGM if BGM.exists() else None
    assemble(pngs, durs, wav, out, bgm)
    if hook:
        try:
            assemble([hook, *pngs[1:]], durs, wav, ig_out, bgm)
        except Exception as e:
            print("[릴스] 인스타용 영상 만들기 실패 — 원래 영상으로:", repr(e)[:200])
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def assemble(pngs: list[Path], durs: list[float], wav: Path | None, out: Path, bgm: Path | None = None) -> Path:
    """장면 이미지(장마다 길이)와 음성(없으면 무음)을 MP4 로 묶는다. longform.py 도 쓴다."""
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg 가 없어요")
    out.parent.mkdir(parents=True, exist_ok=True)
    lst = out.with_suffix(".list.txt")
    lines = []
    for p, sec in zip(pngs, durs):
        lines += [f"file '{p.resolve().as_posix()}'", f"duration {sec:.3f}"]
    lines.append(f"file '{pngs[-1].resolve().as_posix()}'")      # concat 은 마지막 장을 한 번 더 적어야 길이가 맞다
    lst.write_text("\n".join(lines), encoding="utf-8")
    if wav:     # 음량 -16 LUFS 로 맞추고, 마지막 장면 여유까지 무음으로 채운다(-shortest 가 자르지 않게)
        audio, graph = ["-i", str(wav)], f"[1:a]loudnorm=I=-16:TP=-1.5:LRA=11,apad=whole_dur={sum(durs):.3f}"
        if bgm:
            audio += ["-stream_loop", "-1", "-i", str(bgm)]
            graph += f"[v];[2:a]volume={BGM_VOLUME}[b];[v][b]amix=inputs=2:duration=first:normalize=0"
        audio += ["-filter_complex", graph + "[a]", "-map", "0:v", "-map", "[a]", "-ar", "48000"]
    else:
        audio = ["-f", "lavfi", "-t", f"{sum(durs):.3f}", "-i", "anullsrc=r=24000:cl=mono"]
    part = out.with_suffix(".tmp.mp4")
    subprocess.run([ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), *audio,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(part)], check=True)
    os.replace(part, out)
    lst.unlink(missing_ok=True)
    return out


# ── 업로드 ───────────────────────────────────────────────────────────────────
def upload(path: Path, title: str, desc: str) -> str:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    cred = Credentials(None, refresh_token=os.environ["YT_REFRESH_TOKEN"], client_id=os.environ["YT_CLIENT_ID"],
                       client_secret=os.environ["YT_CLIENT_SECRET"], token_uri="https://oauth2.googleapis.com/token",
                       scopes=[UPLOAD_SCOPE])
    yt = build("youtube", "v3", credentials=cred, cache_discovery=False)
    body = {"snippet": {"title": title, "description": desc, "categoryId": "26", "defaultLanguage": "ko",
                        "tags": ["해외직구", "직구", "핫딜", "딜온도"]},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(path), mimetype="video/mp4", resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


# ── 실행 ─────────────────────────────────────────────────────────────────────
def _load(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _tg(msg: str) -> None:
    print(msg)
    import notify
    notify.send(msg, True)


def send_video(path: Path, caption: str) -> None:
    """미리보기를 텔레그램으로. 아티팩트는 로그인해서 zip 을 받아야 해 폰에서 들을 수 없다."""
    token, chat = (re.sub(r"\s", "", os.environ.get(k) or "") for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"))
    if not (token and chat):
        return
    b = "dealondo-preview"
    fields = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                     for k, v in (("chat_id", chat), ("caption", caption[:1000])))
    head = f'--{b}\r\nContent-Disposition: form-data; name="video"; filename="{path.name}"\r\nContent-Type: video/mp4\r\n\r\n'
    body = (fields + head).encode() + path.read_bytes() + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendVideo", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    urllib.request.urlopen(req, timeout=120).close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deals", default="../deals.json")
    ap.add_argument("--state", default="../.shorts/state.json")
    ap.add_argument("--out", default="../out")
    a = ap.parse_args()
    now = dt.datetime.now(KST)
    board = _load(a.deals)
    if not board:
        _tg("⛔ [쇼츠] deals.json 을 읽지 못했어요.")
        return 1
    state = _load(a.state) or {}
    made = {k: v for k, v in (state.get("made") or {}).items()
            if now.date() - dt.date.fromisoformat(v["date"]) < dt.timedelta(days=REPEAT_DAYS)}
    state["made"] = made
    preview = os.environ.get("SHORTS_PREVIEW") == "1"      # 업로드·기록 없이, 이미 만든 딜도 다시 만든다

    def save(deal_id: str, status: str, **extra) -> None:
        if preview:
            return
        made[deal_id] = {"date": now.date().isoformat(), "status": status, **extra}
        os.makedirs(os.path.dirname(a.state) or ".", exist_ok=True)
        with open(a.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)

    pick = (os.environ.get("SHORTS_DEAL") or "").strip()    # 폐기된 딜을 골라 다시 만들기(이미 올린 것은 제외)
    skip = {k: v for k, v in made.items() if v.get("status") == "uploaded"} if pick else made
    cands = candidates(board, {} if preview else skip, now)
    if pick:
        cands = [c for c in cands if c[0]["id"] == pick]
    if not cands:
        (_tg if preview or pick else print)("[쇼츠] 조건 맞는 딜이 없어 오늘은 만들지 않아요.")
        return 0
    d, f = cands[0]
    caps, says, whos = map(list, zip(*script(d, f, now.toordinal())))
    title, desc = meta(d, f, caps, now)
    card = card_fields(d, f, now)
    bad = gate([*caps, *says, title, desc, *map(str, card.values())], allowed_numbers(d, f))
    if bad:
        _tg(f"⛔ [쇼츠] 숫자 게이트에서 폐기: {f['brand']} {f['item']} — 원본에 없는 숫자 {bad[:5]}")
        save(d["id"], "rejected", why=f"gate {bad[:5]}", **ident(d, f))
        return 0

    out = Path(a.out) / f"short_{now:%Y%m%d}_{d['id']}.mp4"
    tmp = Path(tempfile.mkdtemp(prefix="shorts_tts_"))
    note = ""
    if os.environ.get("GCP_TTS_KEY"):
        # '사만 삼천'↔'삼만 삼천' 처럼 비슷하게 들려 받아쓰기가 틀리는 일이 있다(12/17: 4만 3천 → 33,000).
        # 곧바로 폐기하지 않고 말을 늦춰 다시 읽혀 본다. 끝까지 안 들리면 그때 폐기.
        for attempt, rate in enumerate((RATE, RATE - 0.12, RATE - 0.22)):
            parts = []
            for i, s in enumerate(says):
                raw, p = tmp / f"r{i}.wav", tmp / f"t{i}.wav"
                tts(s, raw, ASK_VOICE if whos[i] == "q" else VOICE, rate)
                trim_silence(raw, p)
                parts.append(p)
            wav = tmp / "voice.wav"
            durs = join_wavs(parts, wav)
            heard = transcribe(wav)
            miss = missing_in_transcript(says, heard)
            if not miss:
                break
            print(f"[쇼츠] 받아쓰기에서 {miss[:5]} 안 들림 (속도 {rate:.2f}) → 다시 읽기 {attempt + 1}")
        if miss and not preview:           # 미리보기는 사람이 듣고 판단한다 → 보내되 표시
            _tg(f"⛔ [쇼츠] 받아쓰기 대조에서 폐기: 대본 숫자 {miss[:5]} 이(가) 음성에서 안 들려요.\n받아쓴 문장: {heard[:300]}")
            save(d["id"], "rejected", why=f"whisper {miss[:5]}", **ident(d, f))
            return 0
        if miss:
            note = f" ⚠ 받아쓰기에서 {miss[:5]} 이(가) 안 들림"
    else:
        wav, durs = None, [max(2.0, len(s) / 7) for s in says]      # 시험 실행: 무음, 글자 수로 길이 추정
        print("[쇼츠] GCP_TTS_KEY 없음 — 무음 미리보기만 만들어요.")
    ig_out = out.with_name("ig_" + out.name) if os.environ.get("IG_POSTS") == "1" and not preview else None
    render(d, f, caps, whos, durs, wav, out, now, ig_out)
    print(f"[쇼츠] 영상 {out} ({sum(durs):.1f}초)\n제목: {title}\n" + "\n".join(says))

    if preview:
        send_video(out, f"[쇼츠 미리보기 · 업로드 안 함] {title}{note}" + ("" if wav else " (무음: TTS 키 없음)"))
        return 0
    if not (wav and os.environ.get("YT_REFRESH_TOKEN")):
        run = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
        _tg(f"🎬 [쇼츠 시험] {title}\n업로드 설정 전이라 올리지 않았어요. 영상은 실행 기록의 아티팩트에서 받으세요.\n{run}")
        return 0
    vid = upload(out, title, desc)
    save(d["id"], "uploaded", video=vid, **ident(d, f))
    _tg(f"🎬 [쇼츠] 공개로 올렸어요 — 확인해 주세요. 잘못됐으면 스튜디오에서 비공개로 바꾸면 돼요.\n{title}\n"
        f"https://youtube.com/shorts/{vid}")
    post_reel(ig_out if ig_out and ig_out.exists() else out, title, desc)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:                     # 매일 예약 실행이 조용히 실패하지 않게(로그는 로그인해야 보임)
        _tg(f"🔴 [쇼츠] 실패 — {type(e).__name__}: {html.escape(str(e)[:300])}")
        raise
