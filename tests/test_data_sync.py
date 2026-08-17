from __future__ import annotations

from threading import Event
import time
import unittest

from common_stock.data_sync import (
    DataSourceDescriptor,
    DataSyncJob,
    DataSyncOrchestrator,
    ProcessedBatch,
    RawDataBatch,
)


class SafeBatchError(ValueError):
    pass


class FakeSource:
    source_key = "fake"

    def __init__(self, items: tuple[str, ...] = ("b", "bad", "a")) -> None:
        self._items = items

    @property
    def descriptor(self) -> DataSourceDescriptor:
        return DataSourceDescriptor(
            source_key=self.source_key,
            implementation=type(self).__name__,
            source_type="api",
            label="Fake source",
            requires_file_selection=False,
            configured=True,
            status={"fixture": True},
        )

    def items(self, symbols=None):
        return self._items

    def read(self, item: object) -> RawDataBatch:
        if item == "bad":
            raise SafeBatchError("bad fixture")
        return RawDataBatch("TEST", self.source_key, "api", str(item), item)

    def run_id(self) -> str:
        return "fake-run"


class RecordingProcessor:
    def __init__(self) -> None:
        self.identities: list[str] = []
        self.finalized = 0

    def process(self, batch, repository, run_id, compute):
        self.identities.append(batch.identity)
        return ProcessedBatch("imported", {"rows": 1})

    def finalize(self, summary):
        self.finalized += 1


class BlockingProcessor(RecordingProcessor):
    def __init__(self) -> None:
        super().__init__()
        self.entered = Event()
        self.release = Event()

    def process(self, batch, repository, run_id, compute):
        self.entered.set()
        if not self.release.wait(2):
            raise RuntimeError("test did not release processor")
        return super().process(batch, repository, run_id, compute)


class DataSyncTests(unittest.TestCase):
    def test_orchestrator_preserves_item_order_and_isolates_safe_errors(self) -> None:
        processor = RecordingProcessor()
        orchestrator = DataSyncOrchestrator(
            FakeSource(), processor, object(), safe_batch_errors=(SafeBatchError,)
        )

        result = orchestrator.run(workers=3)

        self.assertEqual(processor.identities, ["b", "a"])
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["rows"], 2)
        self.assertEqual(
            result["failures"],
            [{"item": "bad", "category": "invalid_source_batch"}],
        )
        self.assertGreaterEqual(processor.finalized, 3)

    def test_job_rejects_a_second_run_and_exposes_process_identity(self) -> None:
        processor = BlockingProcessor()
        job = DataSyncJob(
            DataSyncOrchestrator(
                FakeSource(("one",)), processor, object(),
                safe_batch_errors=(SafeBatchError,),
            )
        )
        initial = job.snapshot()

        self.assertEqual(initial["state"], "idle")
        self.assertTrue(initial["instance_id"])
        self.assertTrue(job.start())
        self.assertTrue(processor.entered.wait(1))
        self.assertFalse(job.start())
        processor.release.set()

        deadline = time.monotonic() + 2
        while job.snapshot()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        completed = job.snapshot()
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["generation"], 1)
        self.assertEqual(completed["instance_id"], initial["instance_id"])
        messages = [entry["message"] for entry in completed["logs"]]
        self.assertTrue(any("同步任务已创建" in message for message in messages))
        self.assertTrue(any("开始处理文件 1/1" in message for message in messages))
        self.assertTrue(any("同步完成" in message for message in messages))
        self.assertTrue(all(entry["at"] for entry in completed["logs"]))

        # API callers receive a detached log list and cannot mutate job state.
        completed["logs"].clear()
        self.assertTrue(job.snapshot()["logs"])

        refreshed = job.refresh_source_status("probe complete")
        self.assertEqual(refreshed["state"], "completed")
        self.assertEqual(refreshed["generation"], 1)


if __name__ == "__main__":
    unittest.main()
