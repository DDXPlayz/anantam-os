"""Posts fit each platform's limits when they leave: Instagram's caption and photo shape, X's length."""
import json
import os
import tempfile
import unittest
from urllib.parse import parse_qs

import httpx
from PIL import Image

from app.departments.buffer import BufferPublisher
from app.departments.post_limits import (IG_CAPTION_MAX, IG_HASHTAGS_MAX, X_MAX, fit_instagram_caption,
                                         fit_instagram_image, fit_x, instagram_ratio_ok, x_length)
from app.departments.publisher import InstagramError, InstagramPublisher
from app.media.store import MediaAsset, MediaStore


def picture(path, w, h):
    Image.new("RGB", (w, h), (200, 30, 30)).save(path, "JPEG")
    return path


class Captions(unittest.TestCase):
    def test_short_caption_untouched(self):
        self.assertEqual(fit_instagram_caption("Great day #STEM"), ("Great day #STEM", []))

    def test_too_many_hashtags_keeps_the_first_thirty(self):
        tags = " ".join(f"#t{i}" for i in range(34))
        text, notes = fit_instagram_caption("Robots built today.\n\n" + tags)
        self.assertEqual(text.count("#"), IG_HASHTAGS_MAX)
        self.assertIn("#t0", text)
        self.assertIn("#t29", text)
        self.assertNotIn("#t30", text)
        self.assertTrue(text.startswith("Robots built today."))
        self.assertIn("30 of 34", notes[0])

    def test_too_long_is_cut_at_a_word(self):
        text, notes = fit_instagram_caption("word " * 600)
        self.assertLessEqual(len(text), IG_CAPTION_MAX)
        self.assertTrue(text.endswith("word…"))
        self.assertTrue(notes)

    def test_x_counts_links_as_23_and_fits(self):
        self.assertEqual(x_length("see https://example.org/a/very/long/path/that/goes/on/and/on/forever"), 4 + 23)
        ok = "a" * 270
        self.assertEqual(fit_x(ok), (ok, []))
        long = ("Students built line-following robots today. " * 10).strip() + " #STEM #Robots"
        text, notes = fit_x(long)
        self.assertLessEqual(x_length(text), X_MAX)
        self.assertTrue(notes)
        with_link = "word " * 80 + "https://example.org/post"
        text, _ = fit_x(with_link)
        self.assertLessEqual(x_length(text), X_MAX)
        self.assertTrue(text.endswith("https://example.org/post"))           # the link stays whole


class PhotoShape(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_ratios(self):
        self.assertTrue(instagram_ratio_ok(1080, 1350))       # 4:5
        self.assertTrue(instagram_ratio_ok(1910, 1000))       # 1.91:1
        self.assertFalse(instagram_ratio_ok(1080, 1920))      # 9:16
        self.assertFalse(instagram_ratio_ok(3000, 1000))      # panorama

    def test_accepted_shape_is_used_as_is(self):
        src = picture(os.path.join(self.dir, "square.jpg"), 400, 400)
        self.assertEqual(fit_instagram_image(src, self.dir), src)

    def test_tall_and_wide_are_centre_cropped(self):
        for w, h in ((540, 960), (1500, 400)):
            src = picture(os.path.join(self.dir, f"p{w}.jpg"), w, h)
            out = fit_instagram_image(src, os.path.join(self.dir, "safe"))
            self.assertNotEqual(out, src)
            with Image.open(out) as im:
                self.assertTrue(instagram_ratio_ok(*im.size), im.size)
                self.assertEqual(min(im.size), min(w, h))     # cropped, not shrunk
            self.assertEqual(fit_instagram_image(src, os.path.join(self.dir, "safe")), out)   # made once

    def test_the_copy_is_cut_from_the_face_safe_file(self):
        store = MediaStore(self.dir)
        original = picture(os.path.join(self.dir, "original", "o.jpg"), 540, 960)
        blurred = picture(os.path.join(self.dir, "safe", "o-blurred.jpg"), 540, 960)
        a = MediaAsset("sha", "image", original, faces=1, blurred_path=blurred)
        out = store.instagram_copy(a)
        self.assertTrue(out.endswith("o-blurred-ig.jpg"))     # from the blurred copy, never the original
        store.assets[a.id] = a
        a.activity = "activity:x"
        store.delete_activity("activity:x")
        self.assertFalse(os.path.exists(out))                 # removed with the session's files


def graph(calls, statuses):
    left = list(statuses)

    def handler(request):
        if request.method == "GET":
            calls.append(("status", request.url.path))
            return httpx.Response(200, json={"status_code": left.pop(0) if left else "FINISHED"})
        calls.append((request.url.path, parse_qs(request.content.decode())))
        return httpx.Response(200, json={"id": f"id{len(calls)}"})
    return httpx.Client(transport=httpx.MockTransport(handler))


class ContainerWait(unittest.TestCase):
    def test_photo_waits_until_finished(self):
        calls, waits = [], []
        ig = InstagramPublisher("17", "tok", client=graph(calls, ["IN_PROGRESS", "FINISHED"]), sleep=waits.append)
        self.assertTrue(ig.publish(["https://x/1"], "Hi").startswith("id"))
        kinds = [c[0] if c[0] == "status" else c[0].rsplit("/", 1)[1] for c in calls]
        self.assertEqual(kinds, ["media", "status", "status", "media_publish"])
        self.assertEqual(len(waits), 1)

    def test_carousel_checks_children_and_container(self):
        calls = []
        ig = InstagramPublisher("17", "tok", client=graph(calls, []), sleep=lambda s: None)
        ig.publish(["https://x/1", "https://x/2"], "Hi")
        kinds = [c[0] if c[0] == "status" else c[0].rsplit("/", 1)[1] for c in calls]
        self.assertEqual(kinds, ["media", "media", "status", "status", "media", "status", "media_publish"])

    def test_still_processing_is_not_published(self):
        calls, waits = [], []
        ig = InstagramPublisher("17", "tok", client=graph(calls, ["IN_PROGRESS"] * 20), sleep=waits.append)
        with self.assertRaises(InstagramError) as cm:
            ig.publish(["https://x/1"], "Hi", tries=4, wait=1)
        self.assertFalse(cm.exception.unsure)                 # never published, so a person can post it
        self.assertFalse(any(c[0].endswith("media_publish") for c in calls))
        self.assertEqual(len(waits), 3)                       # bounded

    def test_processing_error_stops(self):
        ig = InstagramPublisher("17", "tok", client=graph([], ["ERROR"]), sleep=lambda s: None)
        with self.assertRaises(InstagramError):
            ig.publish(["https://x/1"], "Hi")

    def test_caption_is_fitted_and_noted(self):
        calls = []
        ig = InstagramPublisher("17", "tok", client=graph(calls, []), sleep=lambda s: None)
        ig.publish(["https://x/1"], "Day " + " ".join(f"#t{i}" for i in range(40)))
        sent = calls[0][1]["caption"][0]
        self.assertEqual(sent.count("#"), 30)
        self.assertTrue(ig.notes)


class BufferX(unittest.TestCase):
    def test_x_post_is_fitted_before_buffer(self):
        seen = []

        def handler(request):
            q = json.loads(request.content)["query"]
            seen.append(q)
            if "organizations" in q:
                return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "o", "name": "A"}]}}})
            if "channels" in q:
                return httpx.Response(200, json={"data": {"channels": [{"id": "ch-x", "service": "twitter"}]}})
            return httpx.Response(200, json={"data": {"createPost": {"post": {"id": "p1"}}}})
        b = BufferPublisher("k", client=httpx.Client(transport=httpx.MockTransport(handler)))
        b.publish("x", "word " * 100)
        text = seen[-1].split('text: "', 1)[1].split('", channelId', 1)[0]
        self.assertLessEqual(len(text), X_MAX)
        self.assertTrue(b.notes)


if __name__ == "__main__":
    unittest.main()
