"""Unit tests for the formatted tool system."""

import json
import unittest

from phantombox.formatted_tools import (
    COMMON_TOOL_NAMES,
    META_TOOL_DEFINITIONS,
    detect_provider_style,
    execute_meta_tool,
    format_single_tool,
    format_tools_for_provider,
    get_full_tool_catalog,
    get_initial_tools,
    search_tools_catalog,
)
from phantombox.tools import execute_tool, check_tool_permission


class TestFormattedTools(unittest.TestCase):

    def test_provider_style_detection(self):
        # OpenAI style providers
        for p in ["openai", "groq", "deepseek", "mistral", "nvidia", "z.ai", "meta", "openrouter", "local"]:
            self.assertEqual(detect_provider_style(p), "openai", f"Expected openai style for {p}")

        # Claude / Anthropic
        for p in ["claude", "anthropic", "claude-3-7-sonnet"]:
            self.assertEqual(detect_provider_style(p), "claude", f"Expected claude style for {p}")

        # Gemini / Google
        for p in ["gemini", "google", "gemini-2.5-flash"]:
            self.assertEqual(detect_provider_style(p), "gemini", f"Expected gemini style for {p}")

    def test_tool_format_openai(self):
        sample = {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
        res = format_single_tool(sample, style="openai")
        self.assertEqual(res["type"], "function")
        self.assertIn("function", res)
        self.assertEqual(res["function"]["name"], "get_weather")
        self.assertIn("parameters", res["function"])

    def test_tool_format_claude(self):
        sample = {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string"}},
                    "required": ["location"],
                },
            },
        }
        res = format_single_tool(sample, style="claude")
        self.assertEqual(res["name"], "get_weather")
        self.assertEqual(res["description"], "Get current weather")
        self.assertIn("input_schema", res)
        self.assertNotIn("type", res)
        self.assertNotIn("function", res)

    def test_tool_format_gemini_flat_and_declaration(self):
        sample = {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get current weather",
                "parameters": {
                    "type": "object",
                    "properties": {"location": {"type": "string", "default": "Paris"}},
                    "required": ["location"],
                },
            },
        }
        # Flat format
        flat = format_single_tool(sample, style="gemini", gemini_format="flat")
        self.assertEqual(flat["type"], "function")
        self.assertEqual(flat["name"], "get_weather")
        self.assertIn("parameters", flat)
        # default keyword removed for gemini safety
        self.assertNotIn("default", flat["parameters"]["properties"]["location"])

        # Declaration format
        decl = format_single_tool(sample, style="gemini", gemini_format="declaration")
        self.assertNotIn("type", decl)
        self.assertEqual(decl["name"], "get_weather")
        self.assertIn("parameters", decl)

        # Batch wrapper for gemini classic declarations
        wrapped = format_tools_for_provider([sample], provider_or_model="gemini", gemini_wrap_declarations=True)
        self.assertIsInstance(wrapped, list)
        self.assertIn("function_declarations", wrapped[0])
        self.assertEqual(wrapped[0]["function_declarations"][0]["name"], "get_weather")

    def test_initial_tools(self):
        tools = get_initial_tools("groq")
        names = [t["function"]["name"] for t in tools]
        # Must include search_tools and all_tools
        self.assertIn("search_tools", names)
        self.assertIn("all_tools", names)
        # Must include common tools
        for c in COMMON_TOOL_NAMES:
            self.assertIn(c, names)

    def test_search_tools_catalog(self):
        # Weather keywords
        weather_matches, msg = search_tools_catalog(["weather", "temperature"])
        names = [t["function"]["name"] for t in weather_matches]
        self.assertIn("get_weather", names)
        self.assertTrue(len(weather_matches) <= 12)

        # File keywords
        file_matches, msg = search_tools_catalog(["file", "read", "content"])
        fnames = [t["function"]["name"] for t in file_matches]
        self.assertTrue("read_file" in fnames or "create_file" in fnames or "write_file" in fnames)

        # Non-existent tool keywords
        empty_matches, empty_msg = search_tools_catalog(["non_existent_flying_saucer_tool_xyz"])
        self.assertEqual(len(empty_matches), 0)
        self.assertIn("No tools found", empty_msg)
        self.assertIn("all_tools", empty_msg)

    def test_execute_meta_tool_all_tools(self):
        res = execute_meta_tool("all_tools", {}, provider_or_model="groq")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["count"] > 10)
        self.assertIn("Full tool catalog", res["message"])
        self.assertIn("only ones that exist", res["message"])

        # Claude style all_tools
        res_claude = execute_meta_tool("all_tools", {}, provider_or_model="claude")
        first_tool = res_claude["tools"][0]
        self.assertIn("input_schema", first_tool)
        self.assertNotIn("type", first_tool)

    def test_execute_meta_tool_search_tools(self):
        res = execute_meta_tool("search_tools", {"keywords": ["timezone", "clock"]}, provider_or_model="groq")
        self.assertEqual(res["status"], "success")
        names = [t["function"]["name"] for t in res["tools"]]
        self.assertIn("timezone_convert", names)

    def test_execute_tool_meta_dispatch(self):
        # Check permission check allows meta tools auto
        allowed, reason, req = check_tool_permission("search_tools", {"keywords": ["calc"]})
        self.assertTrue(allowed)
        self.assertEqual(req, "allowed_auto")

        # Execute through main execute_tool router
        raw_json = execute_tool("search_tools", {"keywords": ["calculate", "math"]}, provider_or_model="groq")
        parsed = json.loads(raw_json)
        self.assertEqual(parsed["status"], "success")
        tool_names = [t["function"]["name"] for t in parsed["tools"]]
        self.assertIn("calculate", tool_names)


if __name__ == "__main__":
    unittest.main()
