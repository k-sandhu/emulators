"""Tests for GitHub repositories CRUD, git contents (with SHA concurrency), branches/refs, commits, and push_commit."""

from __future__ import annotations

import base64
import hashlib

from emulators.testing.helpers import bearer, mint

API = "https://api.github.com"
PAT = "ghp_halcyon_local"


async def test_repo_crud_org_and_user(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)

        # Create org repo with auto_init
        created = await client.post(
            f"{API}/orgs/halcyonadvisory/repos",
            headers=hdrs,
            json={
                "name": "analytics-pipeline",
                "description": "Nightly ETL jobs",
                "private": True,
                "auto_init": True,
            },
        )
        assert created.status_code == 201
        repo = created.json()
        assert repo["full_name"] == "halcyonadvisory/analytics-pipeline"
        assert repo["private"] is True
        assert repo["default_branch"] == "main"
        assert repo["archive_url"] == repo["url"] + "/{archive_format}{/ref}"
        assert repo["assignees_url"] == repo["url"] + "/assignees{/user}"
        assert repo["network_count"] == repo["subscribers_count"] == 0

        # Auto-init created README.md
        readme = await client.get(
            f"{API}/repos/halcyonadvisory/analytics-pipeline/contents/README.md", headers=hdrs
        )
        assert readme.status_code == 200
        assert "analytics-pipeline" in base64.b64decode(readme.json()["content"]).decode()

        # Patch repo
        patched = await client.patch(
            f"{API}/repos/halcyonadvisory/analytics-pipeline",
            headers=hdrs,
            json={"description": "Updated ETL pipeline", "topics": ["etl", "python"]},
        )
        assert patched.status_code == 200
        assert patched.json()["description"] == "Updated ETL pipeline"
        assert patched.json()["topics"] == ["etl", "python"]

        # Create user-owned repo as Maya Chen
        maya_tok = await mint(client, API, user="p018")
        u_repo = await client.post(
            f"{API}/user/repos",
            headers=bearer(maya_tok),
            json={"name": "advisory-sandbox", "private": True, "auto_init": True},
        )
        assert u_repo.status_code == 201
        assert u_repo.json()["full_name"] == "maya-chen/advisory-sandbox"

        # Delete org repo -> 204 then 404
        deleted = await client.delete(f"{API}/repos/halcyonadvisory/analytics-pipeline", headers=hdrs)
        assert deleted.status_code == 204
        gone = await client.get(f"{API}/repos/halcyonadvisory/analytics-pipeline", headers=hdrs)
        assert gone.status_code == 404


async def test_contents_crud_and_sha_optimistic_concurrency(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/halcyon-platform"

        # Directory listing at root
        root = await client.get(f"{repo_base}/contents", headers=hdrs)
        assert root.status_code == 200
        entries = root.json()
        assert isinstance(entries, list)
        names = {e["name"] for e in entries}
        assert {"README.md", "pyproject.toml", "src", ".github"}.issubset(names)

        # Read single file and verify real git blob SHA-1
        readme = await client.get(f"{repo_base}/contents/README.md", headers=hdrs)
        assert readme.status_code == 200
        readme_data = readme.json()
        raw = base64.b64decode(readme_data["content"])
        expected_sha = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        assert readme_data["sha"] == expected_sha
        assert readme_data["encoding"] == "base64"

        # Create new file -> 201
        new_bytes = b"version = '1.2.0'\n"
        put_new = await client.put(
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={
                "message": "docs: add release version note",
                "content": base64.b64encode(new_bytes).decode(),
            },
        )
        assert put_new.status_code == 201
        file_sha = put_new.json()["content"]["sha"]
        assert put_new.json()["commit"]["message"] == "docs: add release version note"

        # Update without sha -> 422
        missing_sha = await client.put(
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={"message": "update without sha", "content": base64.b64encode(b"x").decode()},
        )
        assert missing_sha.status_code == 422

        # Update with stale sha -> 409 Conflict
        stale = await client.put(
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={
                "message": "stale update",
                "content": base64.b64encode(b"version = '1.2.1'\n").decode(),
                "sha": "0" * 40,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["status"] == "409"

        # Update with matching sha -> 200
        updated = await client.put(
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={
                "message": "docs: bump to 1.2.1",
                "content": base64.b64encode(b"version = '1.2.1'\n").decode(),
                "sha": file_sha,
            },
        )
        assert updated.status_code == 200
        new_sha = updated.json()["content"]["sha"]
        assert new_sha != file_sha

        # Delete with stale sha -> 409 Conflict
        del_stale = await client.request(
            "DELETE",
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={"message": "remove file", "sha": file_sha},
        )
        assert del_stale.status_code == 409

        # Delete with current sha -> 200 and file is gone
        deleted = await client.request(
            "DELETE",
            f"{repo_base}/contents/docs/release.txt",
            headers=hdrs,
            json={"message": "docs: remove temporary release note", "sha": new_sha},
        )
        assert deleted.status_code == 200
        assert deleted.json()["content"] is None

        check = await client.get(f"{repo_base}/contents/docs/release.txt", headers=hdrs)
        assert check.status_code == 404


async def test_branches_git_refs_commits_and_push_action(make_client):
    async with make_client("github") as client:
        hdrs = bearer(PAT)
        repo_base = f"{API}/repos/halcyonadvisory/halcyon-platform"

        # List branches
        branches = await client.get(f"{repo_base}/branches", headers=hdrs)
        assert branches.status_code == 200
        branch_names = {b["name"] for b in branches.json()}
        assert {"main", "develop", "feat/rate-limit-metrics"}.issubset(branch_names)

        # Get git ref for main
        main_ref = await client.get(f"{repo_base}/git/ref/heads/main", headers=hdrs)
        assert main_ref.status_code == 200
        main_sha = main_ref.json()["object"]["sha"]
        assert len(main_sha) == 40

        # Create new branch via POST /git/refs
        created_ref = await client.post(
            f"{repo_base}/git/refs",
            headers=hdrs,
            json={"ref": "refs/heads/feat/audit-export", "sha": main_sha},
        )
        assert created_ref.status_code == 201
        assert created_ref.json()["ref"] == "refs/heads/feat/audit-export"
        assert created_ref.json()["object"]["sha"] == main_sha

        # Duplicate ref -> 422
        dup = await client.post(
            f"{repo_base}/git/refs",
            headers=hdrs,
            json={"ref": "refs/heads/feat/audit-export", "sha": main_sha},
        )
        assert dup.status_code == 422

        # Push commit via simulator action
        pushed = await client.post(
            f"{API}/_emulator/actions/push_commit",
            json={
                "repo": "halcyonadvisory/halcyon-platform",
                "branch": "feat/audit-export",
                "author": "maya-chen",
                "message": "feat: add CSV audit exporter",
                "files": {"src/halcyon/exporter.py": "def export_csv() -> str:\n    return 'id,name\\n'\n"},
            },
        )
        assert pushed.status_code == 200
        pushed_sha = pushed.json()["sha"]
        assert pushed_sha != main_sha
        assert pushed.json()["files"][0]["filename"] == "src/halcyon/exporter.py"
        assert pushed.json()["files"][0]["status"] == "added"

        # List commits on branch and inspect single commit
        commits = await client.get(f"{repo_base}/commits?sha=feat/audit-export", headers=hdrs)
        assert commits.status_code == 200
        shas = [c["sha"] for c in commits.json()]
        assert shas[0] == pushed_sha
        assert main_sha in shas

        detail = await client.get(f"{repo_base}/commits/{pushed_sha}", headers=hdrs)
        assert detail.status_code == 200
        assert detail.json()["stats"]["additions"] == 2
        assert detail.json()["author"]["login"] == "maya-chen"
