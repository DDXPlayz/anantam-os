"""Meeting transcripts as files become meeting notes; other documents get a clear answer."""
import io
import os
import tempfile
import unittest
import zipfile

from app.channels.model import InboundMessage
from app.channels.telegram import parse_update
from app.config import Settings
from app.media.transcripts import transcript_text
from app.wiring import build_org
from tests.test_e2e_loop import ENV
from tests.test_media import PhotoSender

VTT = b"""WEBVTT

1
00:00:01.000 --> 00:00:04.000
Dhruva: The grid looks messy, let's pick one colour per month.

2
00:00:05.000 --> 00:00:09.000
Asha: I'll pitch two CSR teams about Arduino kits.
"""


def docx_bytes(paragraphs):
    xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs) + "</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


class TestTranscriptText(unittest.TestCase):
    def test_vtt_drops_timestamps_keeps_speakers(self):
        t = transcript_text(VTT, "meet.vtt")
        self.assertEqual(t.splitlines(), ["Dhruva: The grid looks messy, let's pick one colour per month.",
                                          "Asha: I'll pitch two CSR teams about Arduino kits."])

    def test_docx(self):
        t = transcript_text(docx_bytes(["Meeting notes", "Decided: we post three times a week."]), "m.docx")
        self.assertIn("Decided: we post three times a week.", t)

    def test_too_short_or_broken(self):
        self.assertIsNone(transcript_text(b"hi", "a.txt"))
        self.assertIsNone(transcript_text(b"PK\x03\x04broken", "a.docx"))


class TestTranscriptFlow(unittest.TestCase):
    def build(self, files):
        env = dict(ENV, AOS_NO_ROUTER="1", AOS_DB_PATH=os.path.join(tempfile.mkdtemp(), "a.db"))
        return build_org(Settings(), env=env, senders={"telegram": PhotoSender(files)})

    def test_telegram_document_becomes_notes(self):
        org = self.build({"d1": VTT})
        msg = parse_update({"message": {"message_id": 1, "from": {"id": 100},
                                        "document": {"file_id": "d1", "file_name": "Meet transcript.vtt"}}})
        self.assertEqual(msg.file_names, ["Meet transcript.vtt"])
        r = org.dispatcher.handle(msg)
        self.assertIn("Sorted by rules", r)                              # no AI here: kept line by line
        self.assertEqual(len(org.open_backlog()), 2)
        self.assertEqual(org.dispatcher.activities, [])               # not mistaken for a session report

    def test_other_files_get_a_clear_answer(self):
        org = self.build({"d2": b"%PDF-1.7"})
        r = org.dispatcher.handle(InboundMessage("telegram", "100", media_ids=["d2"], media_kinds=["document"],
                                                 file_names=["budget.pdf"]))
        self.assertIn("I can read meeting transcripts", r)
        self.assertEqual(org.dispatcher.activities, [])


if __name__ == "__main__":
    unittest.main()
