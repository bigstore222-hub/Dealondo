"""임프레스 특가 기사 가격 읽기: 본문만 본다(12/26: 옆 '관련 기사' 제목의 ¥5,689 를 다른 상품 가격으로 읽었다)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import jp

SIDE = '<div class="body"><a href="https://www.amazon.co.jp/dp/B000000000">ドックが5,689円で販売中</a></div>'


def page(body):
    return (f'<html>{SIDE}<!-- google_ad_section_start --><div class="main-contents mainContents">{body}'
            f'<a href="https://www.amazon.co.jp/dp/B0F5PS4PKP">Amazon</a></div><!-- google_ad_section_end -->{SIDE}</html>')


def test_price_from_article_body_only():
    info = jp._impress_info(page("「PRIME」が 11月30日の価格から1万5,660円引きで、10万6,567円 にて購入可能だ。"), "約1万5千円引き")
    assert (info["price"], info["list"]) == (106567.0, 122227.0)
    assert info["shops"] == ["https://www.amazon.co.jp/dp/B0F5PS4PKP"]


def test_no_price_in_body_means_no_price():
    assert jp._impress_info(page("価格は販売ページで確認してほしい。"), "約1万5千円引き")["price"] is None
    assert jp._impress_info(SIDE, "約1万5千円引き") == {"price": None, "list": None, "shops": []}


def test_old_wording_still_read():
    info = jp._impress_info(page("直近価格から1,840円引きの4,440円 で販売中。"), "お買い得")
    assert (info["price"], info["list"]) == (4440.0, 6280.0)


def test_mado_headline_discount_is_not_price():
    assert jp.mado_price("「Apple Watch SE3」が6,400円OFF！Amazonでセール中") is None
    assert jp.mado_price("約1万5千円引きでセール中") is None
    assert jp.mado_price("大玉トラックボールが4,490円から！") == 4490.0
    assert jp.mado_price("3,000円オフで1万2,800円") == 12800.0
