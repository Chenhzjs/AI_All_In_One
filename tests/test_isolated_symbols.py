"""Discovery uses inert source strings. No user files, actual hostnames or credentials."""
import unittest
from unittest.mock import patch

from aihub.isolated_symbols import declared_names, privacy_candidates


class DeclarationTests(unittest.TestCase):
    def test_python_declarations_preserve_spelling_and_alias_parts(self):
        source = """
import os
from math import sqrt
class AihXxxxxxxxxCache:
    def __init__(self, client_id):
        self.ingest_queue = []
        another.external_field = client_id

    async def load_AihXxxxxxxxx_data(self, token=None):
        商品名称, other_count = fetch_records(detail='ok')
        metadata: list[str] = []
        return process(商品名称, metadata)

MAX_DELAY = 60
"""
        self.assertEqual(declared_names("lib/worker.py", source), {
            "AihXxxxxxxxxCache", "ingest_queue", "load_AihXxxxxxxxx_data",
            "商品名称", "other_count", "metadata", "MAX_DELAY",
        })

    def test_python_is_inert_and_ignores_literals_parameters_and_call_arguments(self):
        source = '''
"""def noisy_string(): ..."""
# class HiddenName: pass
async def create_user(user_number=4):
    print("def literal():")
    return generate(user_number=123)
raise RuntimeError("must never run")
'''
        self.assertEqual(declared_names("part.py", source), {"create_user"})

    def test_python_excerpt_and_invalid_tail(self):
        source = ('    # def wrong():\n    async def 新消息缓存(identifier, limit=2):\n'
                  '        AihXxxxxxxxx_items = collect(\n            ignored_argument=1,\n')
        self.assertEqual(declared_names("partial.py", source), {"新消息缓存", "AihXxxxxxxxx_items"})
        self.assertEqual(declared_names("half.pyi", "class Partial:\n    def fetch_data("),
                         {"Partial", "fetch_data"})

    def test_large_python_and_parse_errors(self):
        source = "class ItemStore:\n    pass\n" + "# filler\n" * 26000 + "def last_item(): pass"
        with patch("aihub.isolated_symbols.ast.parse", side_effect=AssertionError("Avoid giant AST")):
            self.assertEqual(declared_names("test.py", source), {"ItemStore", "last_item"})
        with patch("aihub.isolated_symbols.ast.parse", side_effect=RecursionError):
            self.assertEqual(declared_names("small.py", "async def get_records(): pass"), {"get_records"})

    def test_javascript_and_typescript(self):
        source = """
        import {clientLib} from "public-library";
        export interface ResponseShape { count: number }
        export type CacheKey = string
        export class ProjectStore {
          load_AihXxxxxxxxx_data(tracker: string) { return cache.get(tracker) }
        }
        export async function* streamRecords(input) { yield transform(input) }
        const retryBudget = load(firstArg, secondArg), baseDelay = 12
        let 新名称 = "class HiddenReason"
        var projectFlag = true;
        """
        self.assertEqual(declared_names("lib/code.ts", source),
                         {"ResponseShape", "CacheKey", "ProjectStore", "load_AihXxxxxxxxx_data",
                          "streamRecords", "retryBudget", "baseDelay", "新名称", "projectFlag"})

    def test_script_literals_comments_and_identifier_prefixes(self):
        source = r'''
        // let shouldSkip = 2;
        /* class Ignored { fn fake } */
        const bannerText = 'function fakeFn() { }'; // let leak
        const patternText = /class RegexClass/;
        const templateText = `const embedded = "class Hidden"`;
        let copyLabel = "say \" hello. var hidden";
        functionName(argument); object.type; constant = false;
        '''
        self.assertEqual(declared_names("lib/index.mjs", source),
                         {"bannerText", "patternText", "templateText", "copyLabel"})

    def test_common_compiled_declarations(self):
        samples = [
            ("worker.rs", "pub struct MyCache; pub fn release_file() { let mut outputFile = 0; }",
             {"MyCache", "release_file", "outputFile"}),
            ("engine.go", "type ServiceStore struct {}; func (s *ServiceStore) LoadEntry(item string) {}",
             {"ServiceStore", "LoadEntry"}),
            ("widget.java", "public class Widget { private int itemCount; public void flushQueue(int limit) {} }",
             {"Widget", "itemCount", "flushQueue"}),
            ("view.swift", "struct MyView { let titleText: String; func resetScreen() {} }",
             {"MyView", "titleText", "resetScreen"}),
        ]
        for path, source, names in samples:
            with self.subTest(path=path):
                self.assertEqual(declared_names(path, source), names)

    def test_reserved_terms_and_non_code(self):
        self.assertEqual(declared_names("component.py", "for ii in range(3): pass\nlist = []\n__all__ = []"), set())
        for path in ("", "a.txt", "README.md", "assets.json", None):
            self.assertEqual(declared_names(path, "class Ignored: pass"), set())
        for source in ("", None, "\n    ", "  '" + "a" * 250000):
            self.assertEqual(declared_names("part.jsx", source), set())


class PrivacyTests(unittest.TestCase):
    def test_contact_and_internal_domain(self):
        text = "请联系：dev+alerts@demo.example.corp，访问 https://demo.example.internal:8100/path 或 docs.example.local。"
        self.assertEqual(privacy_candidates(text), {
            "dev+alerts@demo.example.corp": "email", "demo.example.internal": "host", "docs.example.local": "host",
        })

    def test_home_prefixes_do_not_include_the_project_path(self):
        text = r"/Users/j.doe/Documents/work /home/阿明/client C:\Users\Alice\src\app.py /Users/u/a"
        self.assertEqual(privacy_candidates(text), {
            "/Users/j.doe": "home", "/home/阿明": "home", r"C:\Users\Alice": "home", "/Users/u": "home",
        })

    def test_labeled_codenames_only(self):
        text = 'Project: Sample, internal code-name = "ExampleName"; 项目代号：示例丁。'
        self.assertEqual(privacy_candidates(text), {"Sample": "codename", "ExampleName": "codename", "示例丁": "codename"})
        for ordinary in ("Python 类和组件库的设计", "import dataclasses", "https://api.internal.example.com",
                         "https://example.org/docs", "project = get_project()", "/Users/Shared/tools", "", None):
            with self.subTest(text=ordinary):
                self.assertEqual(privacy_candidates(ordinary), {})

    def test_no_partial_match_inside_very_long_names(self):
        text = "z" * 100000 + "@example.org /home/" + "q" * 120000 + "/client"
        self.assertEqual(privacy_candidates(text), {})
