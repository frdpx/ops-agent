import os

from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
MODEL_NAME = os.getenv("AGENT_MODEL", "claude-haiku-4-5")
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "8"))
