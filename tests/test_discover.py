from core.models import RawPost
from core.tracker import Tracker
from pipeline.discover import run_discovery
from sources.base import BaseJobSource, DiscoveryBlocked
from sources.linkedin_source import LinkedInSource

CFG = {"search": {"roles": ["SDE"], "locations": ["Pune"], "hiring_phrases": ["we are hiring"], "max_posts_per_run": 10}}


class FakeSource(BaseJobSource):
    def __init__(self, posts=None, blocked=False):
        self.posts, self.blocked = posts or [], blocked

    def fetch_posts(self, roles, locations, keywords, max_results):
        if self.blocked:
            raise DiscoveryBlocked("checkpoint")
        return self.posts


def post(url, text, emails):
    return RawPost(source_platform="LinkedIn", post_url=url, post_text=text, emails=emails)


def test_filters(tmp_path):
    t = Tracker(tmp_path / "db")
    t.add_skipped(Post_URL="seen")
    src = FakeSource([
        post("a", "We are hiring SDEs in Pune, mail hr@a.com", ["hr@a.com"]),
        post("d", "We are hiring SDEs in Delhi, mail hr@d.com", ["hr@d.com"]),
        post("b", "We are hiring in Pune, DM me", []),
        post("c", "Great conference today", ["x@c.com"]),
        post("seen", "We are hiring in Pune", ["y@d.com"]),
    ])
    r = run_discovery(CFG, t, source=src)
    assert [p.post_url for p in r.posts] == ["a"]
    assert (r.no_email, r.not_hiring, r.wrong_location, r.already_seen) == (1, 1, 1, 1)


def test_blocked_becomes_alert(tmp_path):
    r = run_discovery(CFG, Tracker(tmp_path / "db"), source=FakeSource(blocked=True))
    assert r.posts == [] and "checkpoint" in r.alerts[0]


def test_query_builder():
    q = LinkedInSource.build_queries(["SDE", "AI/ML Engineer"], ["Pune", "Remote"], ["I'm hiring", "we are hiring"])
    assert q == ['hiring "SDE"', 'hiring "AI Engineer"', 'hiring "ML Engineer"']


def test_age_hours():
    from core.utils import age_hours
    assert [age_hours(x) for x in ["45m", "5h", "2d", "1w", "?"]] == [0.75, 5, 48, 168, None]

def test_location_rule():
    from pipeline.discover import location_ok
    locs = ["pune", "mumbai", "remote", "hybrid"]
    assert location_ok("Remote role, team in Berlin", locs)
    assert location_ok("Hybrid, Pune office", locs)
    assert not location_ok("Hybrid role in London", locs)
    assert not location_ok("On-site in Delhi", locs)

def test_query_templates():
    q = LinkedInSource.build_queries(["SDE"], [], [], ['hiring "{role}" fresher', '"{role}" "0-2 years"'])
    assert q == ['hiring "SDE" fresher', '"SDE" "0-2 years"']


def test_apply_links_and_sheet(tmp_path):
    from pipeline.discover import apply_links
    from pipeline.portal_sheet import update_portal_sheet
    from openpyxl import load_workbook
    assert apply_links("Apply here: https://acme.com/careers/123 or DM") == ["https://acme.com/careers/123"]
    assert apply_links("Great day at https://acme.com/blog") == []
    posts = [post("old", "Apply https://a.com/careers/1", []), post("new", "Apply https://b.com/jobs/2", [])]
    posts[0].published_date, posts[1].published_date = "2d", "3h"
    f = tmp_path / "portal.xlsx"
    assert update_portal_sheet(f, posts) == 2
    assert update_portal_sheet(f, posts) == 0
    urls = [r[4] for r in load_workbook(f).active.iter_rows(min_row=2, values_only=True)]
    assert urls == ["new", "old"]
