from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class _IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for key, value in attrs if key == "id")


def test_console_markup_has_unique_ids_and_consistent_navigation_icons():
    markup = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    parser = _IdCollector()
    parser.feed(markup)

    assert not [name for name, count in Counter(parser.ids).items() if count > 1]
    assert "#menu-dashboard { gap: 0; }" not in markup
    assert markup.count('<span class="icon"><svg><use href="#i-') == 8


def test_password_panel_uses_dedicated_styles_and_feedback():
    markup = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'class="card security-card"' in markup
    assert 'id="btn-change-password"' in markup
    assert 'id="current-password-feedback" role="alert" aria-live="polite"' in markup
    assert "input::-ms-reveal" in markup
    assert 'class="btn-approve" onclick="changePassword()"' not in markup
    assert "function togglePasswordVisibility" in script
    assert "function updatePasswordFeedback" in script
    assert "function setCurrentPasswordFeedback" in script


def test_user_role_update_refreshes_badge_and_can_roll_back():
    markup = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert ".role-locked" in markup
    assert 'onchange="changeUserRole(${u.id}, this)"' in script
    assert 'data-current-role="${u.role}"' in script
    assert 'title="超级管理员是系统唯一角色，不可修改"' in script
    assert '<option value="super_admin"' not in script
    assert "badge.textContent = getRoleName(newRole)" in script
    assert "badge.className = `role-badge role-${newRole}`" in script
    assert "select.value = previousRole" in script


def test_paper_history_has_filters_pagination_and_distinct_actions():
    markup = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="paper-filter-username"' in markup
    assert 'id="paper-filter-date-from"' in markup
    assert '<label for="paper-filter-date-from">开始日期</label>' in markup
    assert '<label for="paper-filter-date-to">结束日期</label>' in markup
    assert 'type="date" id="paper-filter-date-from"' in markup
    assert 'type="date" id="paper-filter-date-to"' in markup
    assert 'id="paper-date-from-display">请选择</span>' in markup
    assert 'id="paper-date-to-display">请选择</span>' in markup
    assert 'id="paper-pagination"' in markup
    assert "?disposition=inline" in script
    assert "?disposition=attachment" in script
    assert "async function deletePaperTask" in script
    assert "function validatePaperDateFilters" in script
    assert "function updatePaperDateDisplay" in script


def test_login_and_console_share_the_eye_brand():
    login = (ROOT / "static" / "login.html").read_text(encoding="utf-8")
    console = (ROOT / "static" / "index.html").read_text(encoding="utf-8")

    assert "loginEyeGradient" in login
    assert "eyeGradient" in console
    assert "🔮" not in login


def test_review_login_link_redirects_to_requested_review_page():
    login = (ROOT / "static" / "login.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert "function nextUrl()" in login
    assert "!n.startsWith('//')" in login
    assert "requestedPage === 'review'" in script
    assert "encodeURIComponent(next)" in script


def test_source_connectivity_result_is_shown_only_once():
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    function_body = script.split("async function testSourceById", 1)[1].split(
        "function openSourceEditor", 1
    )[0]

    assert "setSourceTestResult(resultBox, r.message, r.success)" in function_body
    assert "setSourceTestResult(resultBox, '测试失败：' + e.message, false)" in function_body
    assert "showToast(r.message" not in function_body
    assert "showToast('测试失败:" not in function_body


def test_review_panel_separates_short_reason_analysis_and_evidence():
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    evidence_body = script.split("function auditEvidenceHtml", 1)[1].split(
        "async function loadReviews", 1
    )[0]

    assert "shortReason" in evidence_body
    assert "[item.summary, item.audit_analysis]" in evidence_body
    assert "详细分析" in evidence_body
    assert "核查建议" in evidence_body
    assert "规则依据" in evidence_body
    assert "命中位置：" in evidence_body
    assert "function reviewSummaryHtml" not in script
