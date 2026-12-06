"""Template for plugging your own vision model into sort-episodes.

Use it with:
    sort-episodes --plugin path/to/custom_backend.py "TV/Show (Year)"
or set SORT_EPISODES_PLUGIN=path/to/custom_backend.py once in your shell profile.

If your model is served through an OpenAI-compatible API (Ollama, LM Studio, vLLM,
OpenRouter, OpenAI, Gemini...), you don't need a plugin: use --backend openai instead.
See the README.

sort-episodes calls ask() once per video file. You get:

    prompt  the full instructions, including the candidate episode list from TVmaze
            and a request to answer in JSON
    images  [overview.jpg, credits.jpg]: two contact sheets (pathlib.Path objects).
            overview = 12 frames across the episode, credits = the opening minutes.
    schema  the JSON schema the answer must follow (useful if your API supports
            structured output)
    model   whatever was passed to --model / SORT_EPISODES_MODEL, or None

Return either a dict like
    {"episode": 3, "last_episode": 3, "confidence": "high",
     "evidence": "Opening credits list guest star X, who only appears in episode 3."}
or the model's raw text reply: sort-episodes will extract the JSON object from it.

Use "episode": 0 when nothing matches. Raise an exception on errors; sort-episodes
will report it and skip renaming that file.
"""
import base64
import json
import os
import urllib.request


def ask(prompt, images, schema, model):
    # ---- Replace this example with a call to your own model. ----
    # This example talks to a local Ollama server's native API
    # (https://github.com/ollama/ollama/blob/main/docs/api.md).
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434") + "/api/generate"
    body = {
        "model": model or "qwen2.5vl",          # any vision-capable model you have pulled
        "prompt": prompt,
        "images": [base64.b64encode(p.read_bytes()).decode() for p in images],
        "format": schema,                       # Ollama can enforce the JSON schema
        "stream": False,
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)["response"]         # raw text; sort-episodes parses the JSON
