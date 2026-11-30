"""Tin cũ chỉ được báo khác đưa lại thì không hiện lại; có diễn biến mới thật mới hiện ở phần Cập nhật."""
import json
from datetime import timedelta

from pipeline import db
from pipeline.config import load_settings
from pipeline.deep import parse_article, to_markdown
from pipeline.models import Article, EventCard, KeyPoint
from pipeline.preview import build_data
from pipeline.summarize import summarize
from tests.test_deep import make_article

SETTINGS = load_settings()


class CardLLM:
    def __init__(self, what_changed=""):
        self.what_changed, self.users = what_changed, []

    def parse(self, step, system, user, output_format, max_tokens):
        self.users.append(user)
        return EventCard(title_vi="Thuế Mỹ", key_points=[KeyPoint(text=f"Ý {i}", source_id=1) for i in range(3)],
                         why_it_matters="Tỷ giá.", what_to_do="Theo dõi ngày 9/12.", affected_goals=["dau_tu"],
                         is_investment_related=True, what_changed=self.what_changed)


def old_event(conn, hours_ago=100):
    """Sự kiện xuất hiện từ bản tin trước (100 giờ trước), đã có thẻ, hôm nay có thêm 3 báo đưa lại."""
    db.insert_articles(conn, [("a", Article(url="https://bbc.com/a", title="US tariffs", source="BBC"))])
    eid = db.create_event(conn, "US tariffs", "thoi_su_kinh_te")
    db.attach(conn, 1, eid)
    old = db.iso(db.now_utc() - timedelta(hours=hours_ago))
    card = {"title_vi": "Thuế Mỹ cũ", "key_points": [{"text": "Mỹ đề xuất thuế", "source_id": 1}], "generated_at": old}
    conn.execute("UPDATE articles SET fetched_at=?, importance=9, impact_dau_tu=9, scored_at=? WHERE id=1", (old, old))
    conn.execute("UPDATE events SET first_seen=?, card_json=?, card_at=?, card_source_count=1, score=8.5, "
                 "source_count=4, last_updated=? WHERE id=?", (old, json.dumps(card), old, db.iso(db.now_utc()), eid))
    for i in range(3):
        db.insert_articles(conn, [(f"n{i}", Article(url=f"https://x{i}.com", title=f"Tariffs echo {i}", source=f"Báo {i}"))])
        conn.execute("UPDATE articles SET importance=6 WHERE id=?", (i + 2,))
        db.attach(conn, i + 2, eid)
    conn.commit()
    return eid


def test_echo_keeps_old_card_and_hides_event(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    eid = old_event(conn)
    llm = CardLLM(what_changed="")
    written, _ = summarize(conn, llm, SETTINGS, http_client=None)
    assert written == 0 and "<the_cu>" in llm.users[0] and "Tariffs echo" in llm.users[0]
    assert "US tariffs" not in llm.users[0].split("</the_cu>")[1]  # chỉ đưa bài mới, không đưa lại bài cũ
    row = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
    assert json.loads(row["card_json"])["title_vi"] == "Thuế Mỹ cũ" and row["dev_at"] is None
    assert build_data(conn, SETTINGS)["events"] == []          # không hiện lại trên trang
    assert db.events_needing_article(conn, 7.0, 24, 20, 2, 12) == []


def test_real_development_shows_in_update_section(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    eid = old_event(conn)
    written, _ = summarize(conn, CardLLM(what_changed="Canada công bố thuế trả đũa 25%"), SETTINGS, http_client=None)
    assert written == 1
    ev = build_data(conn, SETTINGS)["events"]
    assert len(ev) == 1 and ev[0]["is_new"] is False and ev[0]["what_changed"].startswith("Canada")
    # chưa có bài thì viết bài mới; đã có bài thì chỉ viết thêm mục Cập nhật
    assert db.events_needing_article(conn, 7.0, 24, 20, 2, 12)[0]["mode"] == "moi"
    art = parse_article(make_article(170), SETTINGS)
    old = db.iso(db.now_utc() - timedelta(hours=5))
    conn.execute("UPDATE events SET article_json=?, article_at=?, dev_at=? WHERE id=?",
                 (json.dumps(art), db.iso(db.now_utc() - timedelta(hours=6)), old, eid))
    conn.commit()
    assert db.events_needing_article(conn, 7.0, 24, 20, 2, 12)[0]["mode"] == "cap_nhat"


def test_new_event_listed_first(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    old_event(conn)
    db.insert_articles(conn, [("z", Article(url="https://z.com", title="Moody's", source="Z"))])
    nid = db.create_event(conn, "Moody's", "thoi_su_kinh_te")
    conn.execute("UPDATE events SET score=6.9 WHERE id=?", (nid,))
    conn.execute("UPDATE events SET dev_at=? WHERE id=1", (db.iso(db.now_utc()),))
    conn.commit()
    ev = build_data(conn, SETTINGS)["events"]
    assert [e["is_new"] for e in ev] == [True, False]  # tin mới trước dù điểm thấp hơn


def test_update_section_parsed_and_round_trips():
    text = make_article(170).replace("## Chuyện gì đã xảy ra",
                                     "## Cập nhật 29/11\nCanada trả đũa bằng thuế 25% [2].\n\n## Chuyện gì đã xảy ra", 1)
    a = parse_article(text, SETTINGS)
    assert a["updates"][0]["heading"] == "Cập nhật 29/11" and len(a["sections"]) == 6
    again = parse_article(to_markdown(a), SETTINGS)
    assert again["updates"] == a["updates"] and again["sections"] == a["sections"] and again["sources"] == a["sources"]


def test_three_day_issue_counts_older_events_as_new(tmp_path):
    from pipeline.config import issue_hours
    assert SETTINGS["issue"]["period_days"] == 3 and issue_hours(SETTINGS) == 84
    conn = db.connect(tmp_path / "t.db")
    old_event(conn, hours_ago=50)  # 2 ngày trước: vẫn thuộc bản tin 3 ngày này
    data = build_data(conn, SETTINGS)
    assert data["period_days"] == 3 and [e["is_new"] for e in data["events"]] == [True]
    one_day = {**SETTINGS, "issue": {"period_days": 1}}
    assert build_data(conn, one_day)["events"] == []  # bản tin 1 ngày thì tin 50 giờ trước là tin cũ
