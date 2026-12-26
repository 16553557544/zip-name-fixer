#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""zipfix 的自测（只用标准库 unittest，不依赖第三方包）。

运行:
    python -m unittest discover -s tests -v
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import zipfix  # noqa: E402


def make_legacy_zip(path, entries):
    """造一个"老压缩包"：文件名字节按给定编码写，且不置 UTF-8 标志位 (GP bit 11)。

    zipfile 模块对外只会写 UTF-8 名字，所以先用等长的 ASCII 占位名打包，
    再把本地文件头和中央目录里的名字字节原样替换掉。
    entries: [(raw_name_bytes, placeholder_ascii, data_bytes), ...]
    """
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        for raw, placeholder, data in entries:
            assert len(raw) == len(placeholder), (raw, placeholder)
            assert placeholder.isascii()
            zi = zipfile.ZipInfo(placeholder, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, data)
    with open(path, "rb") as fh:
        blob = fh.read()
    for raw, placeholder, _ in entries:
        old = placeholder.encode("ascii")
        assert old in blob, placeholder
        blob = blob.replace(old, raw)
    with open(path, "wb") as fh:
        fh.write(blob)


def legacy_name(text, encoding, fill="a"):
    """把 text 按 encoding 编码后，用等长的 ASCII 占位名返回 (raw, placeholder)。

    fill 用不同字母区分不同条目，避免替换占位名时串条目。
    """
    raw = text.encode(encoding)
    suffix = os.path.splitext(text)[1]
    stem_len = len(raw) - len(suffix)
    placeholder = (fill * stem_len) + suffix
    assert len(placeholder) == len(raw), (raw, placeholder)
    return raw, placeholder


class ZipfixTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _path(self, name):
        return os.path.join(self.root, name)

    def _make_gbk_zip(self):
        path = self._path("gbk.zip")
        entries = [
            (*legacy_name("中文测试.txt", "gbk", "a"), b"hello"),
            (*legacy_name("说明文档.md", "gbk", "b"), b"doc"),
            (b"docs/" + legacy_name("内部笔记.txt", "gbk", "c")[0],
             "docs/" + legacy_name("内部笔记.txt", "gbk", "c")[1], b"note"),
        ]
        make_legacy_zip(path, entries)
        return path

    # -- 原有的 list / fix 逻辑 -------------------------------------------------

    def test_gbk_names_are_detected(self):
        path = self._make_gbk_zip()
        changes = zipfix.analyse(path)
        names = sorted(new for _, new, _ in changes)
        self.assertEqual(names, ["docs/内部笔记.txt", "中文测试.txt", "说明文档.md"])
        self.assertTrue(all(enc == "gb18030" for _, _, enc in changes))

    def test_utf8_flagged_zip_is_untouched(self):
        path = self._path("utf8.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("中文正常.txt", "ok")
            zf.writestr("readme.txt", "ok")
        self.assertEqual(zipfix.analyse(path), [])

    def test_shift_jis_names_are_detected(self):
        path = self._path("jp.zip")
        text = "日本語テスト.txt"
        raw, ph = legacy_name(text, "cp932", "d")
        make_legacy_zip(path, [(raw, ph, b"jp")])
        changes = zipfix.analyse(path)
        self.assertEqual([(new, enc) for _, new, enc in changes], [(text, "cp932")])

    # -- looks_garbled / mcp_hint ----------------------------------------------

    def test_looks_garbled(self):
        self.assertTrue(zipfix.looks_garbled("╓╨╬─▓Γ╩╘.txt"))       # GBK 被按 CP437 读
        self.assertTrue(zipfix.looks_garbled("ô·û{îΩâeâXâg.txt"))  # SJIS 被按 CP437 读
        self.assertFalse(zipfix.looks_garbled("中文测试.txt"))
        self.assertFalse(zipfix.looks_garbled("日本語テスト.txt"))
        self.assertFalse(zipfix.looks_garbled("한국어.txt"))
        self.assertFalse(zipfix.looks_garbled("café.txt"))           # 单个重音字母不算乱码
        self.assertFalse(zipfix.looks_garbled(""))
        self.assertFalse(zipfix.looks_garbled("docs/"))

    def test_mcp_hint_mentions_code_pages(self):
        hint = zipfix.mcp_hint("patch.zip")
        for token in ("-mcp=932", "-mcp=936", "-mcp=949", "19.00", "patch.zip"):
            self.assertIn(token, hint)

    # -- 新增: extract 解压后自检 ----------------------------------------------

    def test_extract_writes_fixed_names(self):
        path = self._make_gbk_zip()
        dest = self._path("out")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_extract(path, dest, expect=None)
        self.assertEqual(code, 0)
        for rel, data in (("中文测试.txt", b"hello"),
                          ("说明文档.md", b"doc"),
                          (os.path.join("docs", "内部笔记.txt"), b"note")):
            full = os.path.join(dest, rel)
            self.assertTrue(os.path.isfile(full), full)
            with open(full, "rb") as fh:
                self.assertEqual(fh.read(), data)
        self.assertNotIn("-mcp=", out.getvalue())

    def test_extract_expect_match_is_silent(self):
        path = self._make_gbk_zip()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_extract(path, self._path("out1"), expect="*.txt")
        self.assertEqual(code, 0)
        self.assertIn("符合预期模式", out.getvalue())

    def test_extract_expect_mismatch_prints_mcp_hint(self):
        path = self._make_gbk_zip()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_extract(path, self._path("out2"), expect="*.patch")
        self.assertEqual(code, 1)
        text = out.getvalue()
        self.assertIn("没有任何解出来的文件名匹配预期模式", text)
        self.assertIn("-mcp=932", text)

    def test_extract_all_garbled_prints_mcp_hint(self):
        # 一个任何候选编码都解不好的包: 原始字节 0x81..0x87 在 GBK / Shift-JIS / UTF-8 下都不成立,
        # 只能按 CP437 解成 üéâäàåç.txt —— 解压后自检应该发现所有名字都像乱码并给 -mcp 提示
        path = self._path("weird.zip")
        raw = b"\x81\x82\x83\x84\x85\x86\x87.txt"
        make_legacy_zip(path, [(raw, "aaaaaaa.txt", b"x")])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_extract(path, self._path("out3"), expect=None)
        self.assertEqual(code, 1)
        self.assertIn("-mcp=932", out.getvalue())

    def test_extract_refuses_non_empty_dest(self):
        path = self._make_gbk_zip()
        dest = self._path("out4")
        os.makedirs(dest)
        with open(os.path.join(dest, "keep.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = zipfix.cmd_extract(path, dest, expect=None)
        self.assertEqual(code, 2)
        self.assertIn("不是空的", err.getvalue())

    def test_extract_blocks_zip_slip(self):
        path = self._path("slip.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("../evil.txt", "bad")
            zf.writestr("good.txt", "ok")
        dest = self._path("out5")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = zipfix.cmd_extract(path, dest, expect=None)
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil.txt")))
        self.assertTrue(os.path.isfile(os.path.join(dest, "good.txt")))
        self.assertIn("不安全的条目路径", err.getvalue())

    # -- 新增: check-dir 已解压目录预检 ----------------------------------------

    def test_check_dir_detects_garbled_names(self):
        d = self._path("extracted")
        os.makedirs(d)
        for nm in ("ô·û{îΩâeâXâg.txt", "正常文件.txt"):
            with open(os.path.join(d, nm), "w", encoding="utf-8") as fh:
                fh.write("x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_check_dir(d, expect=None)
        self.assertEqual(code, 1)
        self.assertIn("-mcp=932", out.getvalue())

    def test_check_dir_clean_passes(self):
        d = self._path("clean")
        os.makedirs(d)
        with open(os.path.join(d, "中文测试.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_check_dir(d, expect="*.txt")
        self.assertEqual(code, 0)
        self.assertNotIn("-mcp=", out.getvalue())

    def test_check_dir_expect_mismatch_hints(self):
        d = self._path("clean2")
        os.makedirs(d)
        with open(os.path.join(d, "readme.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = zipfix.cmd_check_dir(d, expect="*.patch")
        self.assertEqual(code, 1)
        self.assertIn("-mcp=932", out.getvalue())


if __name__ == "__main__":
    unittest.main()