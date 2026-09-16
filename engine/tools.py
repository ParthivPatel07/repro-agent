"""Tool schemas exposed to Claude. These mirror BrowserAgent's methods exactly:
the model calls these, the harness executes the matching method. Keeping the
schema list here (rather than generating it) makes the model's action surface an
explicit, reviewable contract."""
from __future__ import annotations

BROWSER_TOOLS = [
    {
        "name": "open_url",
        "description": "Navigate the browser to a URL. Relative paths like '/checkout' resolve against the app base URL. Returns the HTTP status of the navigation.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Absolute URL or path like /checkout"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "click",
        "description": "Click an element. selector is a Playwright selector: a CSS selector like '#continue', or a text selector like \"text=Continue to payment\", or \"button:has-text('Checkout')\".",
        "input_schema": {
            "type": "object",
            "properties": {"selector": {"type": "string"}},
            "required": ["selector"],
            "additionalProperties": False,
        },
    },
    {
        "name": "type",
        "description": "Fill a text input identified by selector with the given text (clears existing content first).",
        "input_schema": {
            "type": "object",
            "properties": {"selector": {"type": "string"}, "text": {"type": "string"}},
            "required": ["selector", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "select",
        "description": "Choose an option value in a <select> dropdown identified by selector.",
        "input_schema": {
            "type": "object",
            "properties": {"selector": {"type": "string"}, "value": {"type": "string"}},
            "required": ["selector", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "upload_file",
        "description": "Attach a file to a file input identified by selector.",
        "input_schema": {
            "type": "object",
            "properties": {"selector": {"type": "string"}, "file_path": {"type": "string"}},
            "required": ["selector", "file_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "wait",
        "description": "Pause for a number of milliseconds (max 10000). Use sparingly, only when waiting for something to settle.",
        "input_schema": {
            "type": "object",
            "properties": {"ms": {"type": "integer"}},
            "required": ["ms"],
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_dom",
        "description": "Inspect the current page. With no selector, returns visible body text plus a list of interactive controls (links, buttons, inputs) with their ids/names so you can choose selectors. With a selector, returns that element's text.",
        "input_schema": {
            "type": "object",
            "properties": {"selector": {"type": "string"}},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_console",
        "description": "Return recent browser console messages (including JavaScript errors).",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "read_network",
        "description": "Return recent network responses with status codes, and a separate list of any responses with status >= 500 (server errors). Use this to confirm a server error occurred.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "take_screenshot",
        "description": "Capture a full-page screenshot as evidence. Provide a short note describing what it shows.",
        "input_schema": {
            "type": "object",
            "properties": {"note": {"type": "string"}},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "report_reproduced",
        "description": "Call this ONCE you have observed and confirmed the bug (for example a 5xx server error visible in read_network, or the specific failure described in the report). Summarize what failed and the exact evidence.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reproduced": {"type": "boolean", "description": "true if you confirmed the failure, false if you concluded it does not reproduce"},
                "summary": {"type": "string", "description": "What failed and the concrete evidence (status code, endpoint, message)."},
            },
            "required": ["reproduced", "summary"],
            "additionalProperties": False,
        },
    },
]
