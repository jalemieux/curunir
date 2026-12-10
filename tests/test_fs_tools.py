import pytest

from src.tools.fs_tools import exec_glob, exec_grep, exec_read, exec_edit, exec_write


class TestExecGlob:
    def test_finds_files(self, tmp_path, agent_config):
        (tmp_path / "a.py").write_text("hello")
        (tmp_path / "b.txt").write_text("world")
        result = exec_glob({"pattern": "*.py", "path": str(tmp_path)}, agent_config)
        assert "a.py" in result
        assert "b.txt" not in result

    def test_recursive(self, tmp_path, agent_config):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "deep.py").write_text("x")
        result = exec_glob({"pattern": "**/*.py", "path": str(tmp_path)}, agent_config)
        assert "deep.py" in result

    def test_no_matches(self, tmp_path, agent_config):
        result = exec_glob({"pattern": "*.xyz", "path": str(tmp_path)}, agent_config)
        assert result == ""

    def test_default_path(self, agent_config):
        result = exec_glob({"pattern": "*.py"}, agent_config)
        assert isinstance(result, str)

    def test_absolute_pattern_stripped(self, tmp_path, agent_config):
        """Absolute patterns like /**/*.py must be made relative to root_dir."""
        (tmp_path / "a.py").write_text("x")
        result = exec_glob({"pattern": "/**/*.py", "path": str(tmp_path)}, agent_config)
        # Should find the file relative to tmp_path, not scan from /
        assert "a.py" in result

    def test_slash_only_pattern(self, agent_config):
        result = exec_glob({"pattern": "/"}, agent_config)
        assert "error" in result.lower()


class TestExecRead:
    def test_reads_file_with_line_numbers(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("line one\nline two\nline three\n")
        result = exec_read({"file_path": str(f)}, agent_config)
        assert "1\tline one" in result
        assert "2\tline two" in result
        assert "3\tline three" in result

    def test_offset_and_limit(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("a\nb\nc\nd\ne\n")
        result = exec_read({"file_path": str(f), "offset": 2, "limit": 2}, agent_config)
        assert "1\t" not in result
        assert "2\tb" in result
        assert "3\tc" in result
        assert "4\t" not in result

    def test_file_not_found(self, agent_config):
        result = exec_read({"file_path": "/nonexistent/file.txt"}, agent_config)
        assert "error" in result.lower()


class TestExecEdit:
    def test_replaces_unique_string(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("hello world")
        result = exec_edit(
            {"file_path": str(f), "old_string": "hello", "new_string": "goodbye"},
            agent_config,
        )
        assert f.read_text() == "goodbye world"
        assert "ok" in result.lower() or "success" in result.lower() or "replaced" in result.lower()

    def test_fails_if_not_found(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("hello world")
        result = exec_edit(
            {"file_path": str(f), "old_string": "xyz", "new_string": "abc"},
            agent_config,
        )
        assert "not found" in result.lower()

    def test_fails_if_not_unique(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("aa bb aa")
        result = exec_edit(
            {"file_path": str(f), "old_string": "aa", "new_string": "cc"},
            agent_config,
        )
        assert "not unique" in result.lower() or "multiple" in result.lower()
        assert f.read_text() == "aa bb aa"  # unchanged

    def test_replace_all(self, tmp_path, agent_config):
        f = tmp_path / "test.txt"
        f.write_text("aa bb aa")
        result = exec_edit(
            {"file_path": str(f), "old_string": "aa", "new_string": "cc", "replace_all": True},
            agent_config,
        )
        assert f.read_text() == "cc bb cc"


class TestExecWrite:
    def test_creates_file(self, tmp_path, agent_config):
        f = tmp_path / "new.txt"
        result = exec_write({"file_path": str(f), "content": "hello"}, agent_config)
        assert f.read_text() == "hello"

    def test_creates_parent_dirs(self, tmp_path, agent_config):
        f = tmp_path / "a" / "b" / "new.txt"
        exec_write({"file_path": str(f), "content": "deep"}, agent_config)
        assert f.read_text() == "deep"

    def test_overwrites_existing(self, tmp_path, agent_config):
        f = tmp_path / "existing.txt"
        f.write_text("old")
        exec_write({"file_path": str(f), "content": "new"}, agent_config)
        assert f.read_text() == "new"


class TestExecGrep:
    def test_finds_pattern(self, tmp_path, agent_config):
        (tmp_path / "a.py").write_text("def hello():\n    pass\n")
        result = exec_grep({"pattern": "def hello", "path": str(tmp_path)}, agent_config)
        assert "def hello" in result

    def test_no_matches(self, tmp_path, agent_config):
        (tmp_path / "a.py").write_text("nothing here\n")
        result = exec_grep({"pattern": "zzzzz", "path": str(tmp_path)}, agent_config)
        assert result == "" or "no matches" in result.lower()


class TestReadGate:
    """Large-document pre-gate on exec_read (docs/document-ingestion.md step 3)."""

    def _cfg(self, agent_config, gate=200):
        import dataclasses
        return dataclasses.replace(agent_config, read_gate_bytes=gate)

    def _big_file(self, tmp_path, lines=100):
        f = tmp_path / "big.txt"
        f.write_text("\n".join(f"row-{i:04d}" for i in range(1, lines + 1)))
        return f

    def test_gated_read_returns_structural_preview(self, tmp_path, agent_config):
        f = self._big_file(tmp_path)
        result = exec_read({"file_path": str(f)}, self._cfg(agent_config))
        assert "1\trow-0001" in result          # head preview, numbered
        assert "row-0100" not in result          # tail withheld
        assert "100 lines" in result             # totals for offset planning
        assert "offset" in result and "limit" in result
        assert "document-ingest" in result       # routes to the card CLI

    def test_gated_read_returns_card_when_present(self, tmp_path, agent_config):
        f = self._big_file(tmp_path)
        (tmp_path / "big.txt.card.md").write_text("# Document card: big.txt")
        result = exec_read({"file_path": str(f)}, self._cfg(agent_config))
        assert "# Document card: big.txt" in result
        assert str(f) in result                  # points back at the raw file
        assert "row-0001" not in result          # body not inlined

    def test_explicit_limit_bypasses_gate(self, tmp_path, agent_config):
        f = self._big_file(tmp_path)
        result = exec_read(
            {"file_path": str(f), "offset": 98, "limit": 3}, self._cfg(agent_config)
        )
        assert "98\trow-0098" in result
        assert "100\trow-0100" in result
        assert "document-ingest" not in result

    def test_small_file_not_gated(self, tmp_path, agent_config):
        f = tmp_path / "small.txt"
        f.write_text("a\nb\n")
        result = exec_read({"file_path": str(f)}, self._cfg(agent_config))
        assert "1\ta" in result and "2\tb" in result
        assert "document-ingest" not in result

    def test_gate_disabled_when_zero(self, tmp_path, agent_config):
        f = self._big_file(tmp_path)
        result = exec_read({"file_path": str(f)}, self._cfg(agent_config, gate=0))
        assert "row-0100" in result              # full read

    def test_empty_card_falls_back_to_preview(self, tmp_path, agent_config):
        f = self._big_file(tmp_path)
        (tmp_path / "big.txt.card.md").write_text("  \n")
        result = exec_read({"file_path": str(f)}, self._cfg(agent_config))
        assert "1\trow-0001" in result
        assert "document-ingest" in result

    def test_binary_reader_output_is_numbered_and_pageable(self, tmp_path, agent_config):
        # CSV goes through _BINARY_READERS like PDF/DOCX; extracted text must
        # be line-numbered so document-card line refs are read-addressable.
        f = tmp_path / "data.csv"
        f.write_text("\n".join(f"a{i},b{i}" for i in range(1, 11)))
        result = exec_read({"file_path": str(f), "offset": 2, "limit": 2}, agent_config)
        assert "2\ta2\tb2" in result
        assert "3\ta3\tb3" in result
        assert "1\ta1" not in result

    def test_pdf_read_extracts_numbered_text(self, tmp_path, agent_config):
        # Minimal one-page PDF assembled with a correct xref table.
        # Guards the pypdf-based reader: exec_read on a PDF must return
        # extracted text, line-numbered, not an import error.
        stream = b"BT /F1 12 Tf 72 720 Td (Ingestion smoke line) Tj ET"
        objs = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        out, offsets = bytearray(b"%PDF-1.4\n"), []
        for i, body in enumerate(objs, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
        xref_at = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
        for off in offsets:
            out += b"%010d 00000 n \n" % off
        out += (
            b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objs) + 1, xref_at)
        )
        f = tmp_path / "doc.pdf"
        f.write_bytes(bytes(out))
        result = exec_read({"file_path": str(f)}, agent_config)
        assert "error" not in result.lower()
        assert "Ingestion smoke line" in result
        assert "\t" in result  # line-numbered like every other format


class TestRelativePathsResolveAgainstRepoRoot:
    """A relative tool path means repo_root/<path>, matching the bash tool."""

    @pytest.fixture
    def rooted(self, tmp_path):
        from src.config import AgentConfig

        return AgentConfig(repo_root=tmp_path)

    def test_write_then_read_relative(self, tmp_path, rooted):
        out = exec_write({"file_path": "notes/a.txt", "content": "hi"}, rooted)
        assert "Wrote 2 bytes to notes/a.txt" in out
        assert (tmp_path / "notes" / "a.txt").read_text() == "hi"
        assert exec_read({"file_path": "notes/a.txt"}, rooted) == "1\thi"

    def test_edit_relative(self, tmp_path, rooted):
        (tmp_path / "e.txt").write_text("old")
        out = exec_edit({"file_path": "e.txt", "old_string": "old", "new_string": "new"}, rooted)
        assert "Replaced 1" in out
        assert (tmp_path / "e.txt").read_text() == "new"

    def test_missing_relative_reports_the_given_path(self, rooted):
        assert exec_read({"file_path": "nope.txt"}, rooted) == "Error: File not found: nope.txt"

    def test_glob_default_root_is_repo_root(self, tmp_path, rooted):
        (tmp_path / "x.py").write_text("")
        assert exec_glob({"pattern": "*.py"}, rooted).split() == ["x.py"]

    def test_grep_relative_path(self, tmp_path, rooted):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "f.txt").write_text("needle here\n")
        out = exec_grep({"pattern": "needle", "path": "sub"}, rooted)
        assert "needle here" in out
        assert str(tmp_path) not in out  # output paths stay relative

    def test_absolute_paths_pass_through(self, tmp_path, rooted):
        target = tmp_path / "abs.txt"
        exec_write({"file_path": str(target), "content": "x"}, rooted)
        assert target.read_text() == "x"


class TestSiblingGate:
    """An agent's fs tools refuse the private data of its siblings."""

    @pytest.fixture
    def cfg(self, tmp_path, agent_config):
        sibling = tmp_path / "agents" / "other"
        (sibling / "conversations").mkdir(parents=True)
        (sibling / "conversations" / "c.md").write_text("secret plan")
        (tmp_path / "shared.txt").write_text("secret shared")
        agent_config.refused_roots = [sibling]
        return agent_config

    def secret(self, tmp_path):
        return str(tmp_path / "agents" / "other" / "conversations" / "c.md")

    def test_read_grep_glob_edit_write_refused(self, tmp_path, cfg):
        f = self.secret(tmp_path)
        assert "private data" in exec_read({"file_path": f}, cfg)
        assert "private data" in exec_grep({"pattern": "secret", "path": f}, cfg)
        assert "private data" in exec_glob({"pattern": "*", "path": str(tmp_path / "agents" / "other")}, cfg)
        assert "private data" in exec_edit({"file_path": f, "old_string": "secret", "new_string": "x"}, cfg)
        assert "private data" in exec_write({"file_path": f, "content": "x"}, cfg)
        assert (tmp_path / "agents" / "other" / "conversations" / "c.md").read_text() == "secret plan"

    def test_attach_refused(self, tmp_path, cfg):
        from src.tools.attach import exec_attach
        attachments = []
        assert "private data" in exec_attach({"path": self.secret(tmp_path)}, cfg, attachments)
        assert attachments == []

    def test_own_and_shared_files_work(self, tmp_path, cfg):
        assert "secret shared" in exec_read({"file_path": str(tmp_path / "shared.txt")}, cfg)
        assert "Wrote" in exec_write({"file_path": str(tmp_path / "mine.txt"), "content": "ok"}, cfg)

    def test_dotdot_does_not_get_round_it(self, tmp_path, cfg):
        f = str(tmp_path / "agents" / "x" / ".." / "other" / "conversations" / "c.md")
        assert "private data" in exec_read({"file_path": f}, cfg)

    def test_symlink_does_not_get_round_it(self, tmp_path, cfg):
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "agents" / "other")
        assert "private data" in exec_read({"file_path": str(link / "conversations" / "c.md")}, cfg)
        assert "secret plan" not in exec_grep({"pattern": "secret", "path": str(link)}, cfg)

    def test_grep_over_parent_skips_the_refused_subtree(self, tmp_path, cfg):
        out = exec_grep({"pattern": "secret", "path": str(tmp_path)}, cfg)
        assert "secret shared" in out
        assert "secret plan" not in out

    def test_grep_over_parent_with_glob_filter(self, tmp_path, cfg):
        out = exec_grep({"pattern": "secret", "path": str(tmp_path), "glob": "**/*"}, cfg)
        assert "secret plan" not in out

    def test_glob_over_parent_skips_the_refused_subtree(self, tmp_path, cfg):
        out = exec_glob({"pattern": "**/*", "path": str(tmp_path)}, cfg)
        assert "shared.txt" in out
        assert "c.md" not in out

    def test_symlinked_file_in_a_searched_dir_is_skipped(self, tmp_path, cfg):
        (tmp_path / "pub").mkdir()
        (tmp_path / "pub" / "l.md").symlink_to(self.secret(tmp_path))
        assert "secret plan" not in exec_grep({"pattern": "secret", "path": str(tmp_path / "pub")}, cfg)
        assert "l.md" not in exec_glob({"pattern": "*", "path": str(tmp_path / "pub")}, cfg)

    def test_no_refused_roots_changes_nothing(self, tmp_path, cfg):
        cfg.refused_roots = []
        assert "secret plan" in exec_read({"file_path": self.secret(tmp_path)}, cfg)
        assert "secret plan" in exec_grep({"pattern": "secret", "path": str(tmp_path)}, cfg)


class TestSecretRefusals:
    """The fixed refusals for a root process's secrets (src.container.secret_roots)."""

    @pytest.fixture
    def cfg(self, tmp_path, agent_config):
        from src.container import secret_roots
        agent_config.refused_roots = secret_roots(tmp_path, {})
        agent_config.refuse_env_files = True
        (tmp_path / ".ws-token").write_text("tok-secret")
        (tmp_path / "email_state.json").write_text("tok-secret")
        (tmp_path / "plain.txt").write_text("tok-secret")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "portal.env").write_text("tok-secret")
        (tmp_path / ".env").write_text("tok-secret")
        (tmp_path / ".env.local").write_text("tok-secret")
        return agent_config

    @pytest.mark.parametrize("rel", [".ws-token", "email_state.json", ".env", ".env.local", "sub/portal.env"])
    def test_files_under_the_shared_area_are_refused(self, tmp_path, cfg, rel):
        f = str(tmp_path / rel)
        assert "private data" in exec_read({"file_path": f}, cfg)
        assert "private data" in exec_grep({"pattern": "tok", "path": f}, cfg)
        assert "private data" in exec_glob({"pattern": "*", "path": f}, cfg)

    @pytest.mark.parametrize("path", [
        "/proc", "/proc/self/environ", "/proc/1/environ", "/run/secrets", "/run/secrets/x",
        "/root", "/root/.ssh/id_rsa", "/etc/shadow", "/var/run/docker.sock", "/run/docker.sock",
    ])
    def test_system_places_are_refused(self, cfg, path):
        assert "private data" in exec_read({"file_path": path}, cfg)
        assert "private data" in exec_grep({"pattern": "x", "path": path}, cfg)
        assert "private data" in exec_glob({"pattern": "*", "path": path}, cfg)
        assert "private data" in exec_write({"file_path": path, "content": "x"}, cfg)

    def test_a_search_over_the_parent_finds_none_of_them(self, tmp_path, cfg):
        out = exec_grep({"pattern": "tok-secret", "path": str(tmp_path)}, cfg)
        assert "plain.txt" in out
        for name in (".ws-token", "email_state.json", ".env", "portal.env"):
            assert name not in out
        assert ".ws-token" not in exec_glob({"pattern": "**/*", "path": str(tmp_path)}, cfg)

    def test_a_symlink_to_the_token_is_refused(self, tmp_path, cfg):
        (tmp_path / "link.txt").symlink_to(tmp_path / ".ws-token")
        assert "private data" in exec_read({"file_path": str(tmp_path / "link.txt")}, cfg)

    def test_nothing_is_refused_without_isolation(self, tmp_path, agent_config):
        (tmp_path / ".env").write_text("tok-secret")
        assert "tok-secret" in exec_read({"file_path": str(tmp_path / ".env")}, agent_config)
