import os

os.environ["ORION_DATA_DIR"] = r"C:\Users\Richard\AppData\Local\Temp\opencode\orion-ollama-test"
from orion.models.host_openai_compatible import OpenAICompatibleLocalModelHost
from orion.core.services import build_default_services
from orion.core.service import OrionCore
from orion.models import ModelProfile, BaseModelRef

host = OpenAICompatibleLocalModelHost("ollama", endpoint="http://127.0.0.1:11434/v1")
services = build_default_services(model_host=host, provider_config=None)
print("is_mock:", services.model_manager.is_mock)
profile = ModelProfile(
    profile_id="ollama-tinyllama",
    base_model=BaseModelRef(identity="tinyllama:latest", backend="ollama"),
    compatibility={"endpoint": "http://127.0.0.1:11434/v1"},
)
services.model_manager.load_profile(profile)
print("model ready:", services.model_manager.is_ready)
core = OrionCore(services=services)
core.start()
print("core state:", core.state.value)
try:
    conv = services.conversation_manager.create("Validation")
    chunks = []
    result = services.conversation_manager.respond(
        conv.conversation_id, "Reply with exactly: ORION_OK", on_delta=chunks.append
    )
    print("conversation status:", result.status)
    print("response:", "".join(chunks)[:200])
except Exception as e:
    print("conversation error:", type(e).__name__, e)
core.stop()
print("done")
