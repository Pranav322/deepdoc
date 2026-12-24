from __future__ import annotations


from .builders import _make_updater


def test_handle_deleted_files_removes_file_from_owned_files(tmp_repo_with_plan):
    """Partially deleted bucket loses the deleted file but stays in plan, marked stale."""
    from deepdoc.smart_update_v2 import ChangeSet
    from tests.conftest import make_bucket, make_plan

    root, _plan = tmp_repo_with_plan
    bucket = make_bucket("Payment System", "payment", ["payment.py", "utils.py"])
    plan = make_plan([bucket])
    plan.nav_structure = {"Core": ["payment"]}

    cs = ChangeSet(deleted_files=["payment.py"])
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    payment_bucket = next(b for b in updated_plan.buckets if b.slug == "payment")
    assert "payment.py" not in payment_bucket.owned_files
    assert "utils.py" in payment_bucket.owned_files
    assert "payment" in cs.stale_bucket_slugs


def test_handle_deleted_files_removes_orphaned_bucket_and_mdx(tmp_repo_with_plan):
    """When all files in a bucket are gone, the bucket and its MDX are removed."""
    from deepdoc.smart_update_v2 import ChangeSet
    from deepdoc.persistence_v2 import save_plan
    from tests.conftest import make_bucket, make_plan, write_ledger

    root, _plan = tmp_repo_with_plan
    output_dir = root / "docs"
    output_dir.mkdir(exist_ok=True)

    # Create the MDX file that should be deleted
    mdx_file = output_dir / "payment.mdx"
    mdx_file.write_text("# Payment\n", encoding="utf-8")

    bucket = make_bucket("Payment System", "payment", ["payment.py", "utils.py"])
    plan = make_plan([bucket])
    plan.nav_structure = {"Core": ["payment"]}
    save_plan(plan, root)

    # Write a ledger entry so cleanup_stale_generated_files knows about payment.mdx
    write_ledger(
        root,
        {
            "payment": {
                "slug": "payment",
                "title": "Payment System",
                "bucket_type": "system",
                "section": "core",
                "doc_path": "payment.mdx",
                "success": True,
                "word_count": 100,
                "file_hashes": {"payment.py": "abc", "utils.py": "def"},
            }
        },
    )

    cs = ChangeSet(orphaned_bucket_slugs=["payment"])
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    assert not any(b.slug == "payment" for b in updated_plan.buckets)
    assert not mdx_file.exists()
    assert cs.deleted_doc_paths == ["payment.mdx"]
    assert "payment" not in updated_plan.nav_structure.get("Core", [])


def test_handle_deleted_files_noop_when_nothing_deleted(tmp_repo_with_plan):
    """When no deletions, plan is returned unchanged."""
    from deepdoc.smart_update_v2 import ChangeSet
    from tests.conftest import make_bucket, make_plan

    root, _plan = tmp_repo_with_plan
    bucket = make_bucket("Auth System", "auth", ["auth.py"])
    plan = make_plan([bucket])

    cs = ChangeSet()
    updater = _make_updater(root)
    updated_plan = updater._handle_deleted_files(plan, cs)

    assert len(updated_plan.buckets) == 1
    assert updated_plan.buckets[0].slug == "auth"


def test_merge_targeted_plan_mutates_existing_by_slug(tmp_repo_with_plan):
    """Replanned bucket matching existing slug is mutated in-place, not duplicated."""
    from deepdoc.v2_models import RepoScan
    from tests.conftest import make_bucket, make_plan

    root, _ = tmp_repo_with_plan
    existing_bucket = make_bucket("Auth System", "auth", ["auth.py"])
    existing_plan = make_plan([existing_bucket])

    # Replanned bucket for same slug with an extra file
    replanned_bucket = make_bucket("Auth System v2", "auth", ["auth.py", "oauth.py"])
    new_plan = make_plan([replanned_bucket])

    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={},
        parsed_files={},
        file_contents={},
        giant_file_clusters={},
    )
    updater = _make_updater(root)
    merged, added, updated_slugs = updater._merge_targeted_plan(
        existing_plan, new_plan, scan
    )

    # No new bucket should be added — the existing one is mutated
    assert added == []
    # The existing bucket should now own both files
    assert "oauth.py" in existing_bucket.owned_files
    # The slug should appear in updated_existing_slugs since owned_files changed
    assert "auth" in updated_slugs
    # Plan still has exactly one bucket (no duplication)
    assert len(merged.buckets) == 1


def test_merge_targeted_plan_adds_genuinely_new_bucket(tmp_repo_with_plan):
    """A replanned bucket with no matching slug or semantic_id is appended as new."""
    from deepdoc.v2_models import RepoScan
    from tests.conftest import make_bucket, make_plan

    root, _ = tmp_repo_with_plan
    existing_plan = make_plan([make_bucket("Auth System", "auth", ["auth.py"])])
    new_plan = make_plan([make_bucket("Payment Flow", "payment", ["payment.py"])])

    scan = RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=[],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
        file_line_counts={},
        parsed_files={},
        file_contents={},
        giant_file_clusters={},
    )
    updater = _make_updater(root)
    merged, added, updated_slugs = updater._merge_targeted_plan(
        existing_plan, new_plan, scan
    )

    assert len(added) == 1
    assert added[0].slug == "payment"
    assert len(merged.buckets) == 2
    assert updated_slugs == []


def test_replanned_page_joins_the_renamed_published_one(tmp_repo_with_plan):
    """The outline review named the page, and an update proposes it by file name."""
    from tests.conftest import make_bucket, make_plan
    from tests.planner.builders import _make_scan

    root, _ = tmp_repo_with_plan
    files = ["engine_core.py"]
    published = make_bucket("Invoice Rules", "invoice-rules", files, section="Billing")
    again = make_bucket("Engine Core", "engine-core", [*files], section="Src")
    apart = make_bucket("Mail", "mail", ["engine_core.py", "mail.py"], section="Src")

    merged, added, _ = _make_updater(root)._merge_targeted_plan(
        make_plan([published]), make_plan([again, apart]), _make_scan()
    )

    assert [b.slug for b in added] == ["mail"]
    assert (published.title, published.section) == ("Invoice Rules", "Billing")
    assert {b.slug for b in merged.buckets} == {"invoice-rules", "mail"}
