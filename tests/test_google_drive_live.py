"""Opt-in anonymous integration check for the public Google Drive dataset."""

from __future__ import annotations

import os
import unittest

from common_stock.google_drive_sync import (
    DriveReaderConfig,
    PublicDriveReader,
    parse_source_chain,
)


class GoogleDriveLiveTests(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("COMMON_STOCK_RUN_LIVE_DRIVE_TESTS") == "1",
        "set COMMON_STOCK_RUN_LIVE_DRIVE_TESTS=1 to access the public Drive dataset",
    )
    def test_public_reader_can_fetch_and_validate_latest_manifest(self) -> None:
        config = DriveReaderConfig.from_environment()
        self.assertEqual(config.access_mode, "public")

        payload = PublicDriveReader(config.public_manifest_url or "").fetch_manifest()
        chain = parse_source_chain(payload)

        self.assertGreaterEqual(len(chain.files), 1)
        self.assertLessEqual(chain.full.data_end_date, chain.latest_data_end_date)


if __name__ == "__main__":
    unittest.main()
