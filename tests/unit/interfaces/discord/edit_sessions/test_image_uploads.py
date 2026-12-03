"""Attachment listener ownership is independent across users and channels."""

import unittest

from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions


class ImageUploadSessionsTests(unittest.TestCase):
    def test_one_listener_per_user_channel_and_only_owner_can_release_it(self):
        uploads = ImageUploadSessions()
        first = uploads.claim(1, 10)
        self.assertIsNotNone(first)
        self.assertIsNone(uploads.claim(1, 10))
        self.assertIsNotNone(uploads.claim(2, 10))
        self.assertIsNotNone(uploads.claim(1, 11))
        uploads.release(1, 10, object())
        self.assertIsNone(uploads.claim(1, 10))
        uploads.release(1, 10, first)
        second = uploads.claim(1, 10)
        self.assertIsNotNone(second)
        uploads.release(1, 10, first)
        self.assertIsNone(uploads.claim(1, 10))
