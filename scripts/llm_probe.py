# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
import asyncio
import sys

from dotenv import load_dotenv

load_dotenv(override=False)
from sirius.core.netenv import sanitize_proxy_env  # noqa: E402

sanitize_proxy_env()

from sirius.core.config import Settings  # noqa: E402
from sirius.llm.client import OpenAILlmClient  # noqa: E402
from sirius.tools import to_openai_specs  # noqa: E402

VARIANT = sys.argv[1] if len(sys.argv) > 1 else "tools"


async def main() -> None:
    settings = Settings.from_env()
    client = OpenAILlmClient(settings.llm_providers[0])
    messages = [{"role": "user", "content": "Reply with exactly: READY"}]
    try:
        if VARIANT == "bare":
            resp = await client.generate(messages)
        elif VARIANT == "cachekey":
            resp = await client.generate(messages, prompt_cache_key="sirius:probe:1")
        elif VARIANT == "tools":
            resp = await client.generate(messages, tools=to_openai_specs())
        elif VARIANT == "tools-cachekey":
            resp = await client.generate(
                messages, tools=to_openai_specs(), prompt_cache_key="sirius:probe:1"
            )
        elif VARIANT == "one-tool":
            resp = await client.generate(
                messages, tools=to_openai_specs({"get_klines"})
            )
        print(VARIANT, "OK:", (resp.content or "")[:40])
    except Exception as exc:  # noqa: BLE001
        print(VARIANT, "FAIL:", str(exc)[:200])
    finally:
        await client.close()


asyncio.run(main())
