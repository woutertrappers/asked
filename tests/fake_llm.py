"""Stands in for `claude -p` in tests: reads the prompt on stdin, answers in the expected shape."""
import json
import re
import sys

prompt = sys.stdin.read()
if "=== NEW ANALYSES ===" in prompt:
    print("=== TOPIC: image-upload | Image upload ===\n# Image upload\n## Status\nWorks.\n\n=== DIGEST ===\n# Digest\n")
elif "=== ITEMS ===" in prompt:
    print(json.dumps({"topics": [{"slug": "image-upload", "title": "Image upload", "done": [], "decisions": [], "open": [],
                                  "lessons": [], "upcoming": []}], "recurring_problems": [], "skill_candidates": []}))
elif "=== CURRENT CANON ===" in prompt:
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    print(json.dumps({"proposals": [
        {"kind": "lessons", "topic": "Image upload", "text": "Resize images in the worker, never in the web request.",
         "source": ["2026-12-02 11:00"], "replaces": None, "why": "requests timed out twice"},
        {"kind": "memory", "topic": "image-upload", "text": f"The storage token is {token}.", "source": [], "why": "x"},
        {"kind": "decisions", "topic": "image-upload", "text": "Maybe move resizing to a CDN later.", "source": [],
         "why": "y"},
    ]}))
elif (canon_ids := re.findall(r"^\[(c-[0-9a-f]{6})\] ", prompt, re.M)):
    print(json.dumps({i: "image resize worker upload afbeelding" for i in canon_ids}))
else:
    ids = re.findall(r"^\[(e-[0-9a-f]{8})\]$", prompt, re.M)
    print("```json\n" + json.dumps({i: "tabel table verdwenen missing" for i in ids}) + "\n```")
