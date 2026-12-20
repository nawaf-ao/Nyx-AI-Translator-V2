"""Revision safety for persisted bilingual editorial decisions and provider packets."""
import pytest

from nyx_ai_translator.reports.bilingual import BilingualReview


def subtitle(lines):
    return "".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},900\n{line}\n\n"
                   for i, line in enumerate(lines, 1))


@pytest.mark.parametrize("change", ["newlines", "timing", "negation", "moved-repeat"])
def test_revised_source_never_inherits_an_approved_occurrence(tmp_path, change):
    lines = ["Wait here.", "Open it.", "Leave now.", "Open it."]
    a, b, ledger = [tmp_path / f for f in ("show.en.srt", "show.fr.srt", "work.sqlite")]
    original = subtitle(lines).encode()
    draft = subtitle(["Attends.", "Ouvre.", "Pars.", "Ouvre."]).encode()
    a.write_bytes(original)
    b.write_bytes(draft)
    review = BilingualReview(ledger, a, b)
    packet = review.packet()
    response = dict(snapshot=review.key, checked_ids=packet["ids"], issues=[
        dict(id="2", category="meaning", source_quote="Open it.", reason="Restore object",
             replacement="Ouvre-le.")])
    review.record(packet, response)
    review.decide("2", "accept")
    revised = {
        "newlines": original.replace(b"\n", b"\r\n"),
        "timing": original.replace(b"00:00:02,000", b"00:00:02,100"),
        "negation": subtitle([lines[0], "Do not open it.", *lines[2:]]).encode(),
        "moved-repeat": subtitle([lines[0], lines[2], lines[1], lines[3]]).encode(),
    }[change]
    a.write_bytes(revised)
    with pytest.raises(ValueError):
        review.export()
    with pytest.raises(ValueError):
        BilingualReview(ledger, a, b)
    assert b.read_bytes() == draft and not list(tmp_path.glob("*.reviewed*"))
    a.write_bytes(original)
    assert BilingualReview(ledger, a, b).status()["proposals"][0]["decision"] == "accept"
