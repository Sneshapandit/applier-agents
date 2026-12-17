from core.email_extract import extract_emails


def test_plain_email():
    assert extract_emails("Send your CV to Jane.Doe@Acme.io today!") == ["jane.doe@acme.io"]


def test_obfuscated_forms():
    text = "Mail jane [at] acme [dot] com or bob(at)corp(dot)in"
    assert extract_emails(text) == ["jane@acme.com", "bob@corp.in"]


def test_mailto_and_trailing_punctuation():
    assert extract_emails("Apply: mailto:hr@startup.ai.") == ["hr@startup.ai"]


def test_drops_noreply_placeholders_and_images():
    text = "noreply@acme.com, you@example.com, logo@2x.png, real@acme.com"
    assert extract_emails(text) == ["real@acme.com"]


def test_deduplicates_case_insensitively():
    assert extract_emails("HR@Acme.com and hr@acme.com") == ["hr@acme.com"]


def test_empty():
    assert extract_emails("") == []
    assert extract_emails("We are hiring! DM me.") == []
