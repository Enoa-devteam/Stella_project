# SPDX-License-Identifier: AGPL-3.0
# Copyright (c) 2026 Stella Project Contributors
# 本文件以 AGPL-3.0 许可证发布，全文见项目根目录 LICENSE。
"""Compatibility alias and CLI trampoline for :mod:`mneme.markdown_sync`."""

from __future__ import annotations

import sys as _sys

from mneme import markdown_sync as _canonical

if __name__ == "__main__":
    import runpy as _runpy

    _runpy.run_module("mneme.markdown_sync", run_name="__main__", alter_sys=True)
else:
    _sys.modules[__name__] = _canonical
