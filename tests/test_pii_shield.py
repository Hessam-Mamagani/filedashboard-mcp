from filedashboard_mcp.pii_shield import PiiShield


def test_deterministic_cross_file_pii_masking():
    shield = PiiShield(enabled=True)
    text_a = (
        "Contact lena.weber@apex-demo.example | IBAN DE89 3704 0044 0532 0130 00 "
        "| Phone +49 89 4120 7788 | Key sk-1234567890abcdef1234"
    )
    text_b = "Invoice paid by lena.weber@apex-demo.example to DE89 3704 0044 0532 0130 00"

    clean_a = shield.scrub_text(text_a, source_hint="file_a")
    clean_b = shield.scrub_text(text_b, source_hint="file_b")

    assert "lena.weber@apex-demo.example" not in clean_a
    assert "DE89 3704" not in clean_a
    assert "+49 89 4120 7788" not in clean_a
    assert "sk-1234567890abcdef1234" not in clean_a

    # Same email & IBAN across two files must receive the exact same deterministic tokens
    assert "[EMAIL_001]" in clean_a and "[EMAIL_001]" in clean_b
    assert "[IBAN_001]" in clean_a and "[IBAN_001]" in clean_b
    assert "[API_SECRET_001]" in clean_a

    summary = shield.summary()
    assert summary.total_masked >= 6
    assert summary.unique_entities == 4
    assert shield.reveal_local(clean_b) == text_b


def test_tckn_checksum_avoids_sku_false_positives():
    shield = PiiShield(enabled=True)
    # 10000000146 is a mathematically valid TCKN checksum test number; 12345678901 is invalid
    sample = "Valid ID 10000000146 vs Part Serial 12345678901"
    cleaned = shield.scrub_text(sample, source_hint="hr_export")
    assert "[NATIONAL_ID_001]" in cleaned
    assert "10000000146" not in cleaned
    assert "12345678901" in cleaned
