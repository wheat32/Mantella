import json
from pathlib import Path
from src.config.types.config_value import ConfigValue, ConfigValueTag
from src.config.types.config_value_bool import ConfigValueBool
from src.config.types.config_value_int import ConfigValueInt
from src.config.types.config_value_multi_selection import ConfigValueMultiSelection
from src.config.types.config_value_selection import ConfigValueSelection
from src.config.types.config_value_string import ConfigValueString
from src import utils


def _scan_action_names() -> list[str]:
    """Scan action JSON files and return a lightweight sorted list of action names.
    """
    actions_dir = Path(utils.resolve_path()) / "data" / "actions"
    if not actions_dir.exists():
        return []

    names = []
    for file_path in actions_dir.glob("*.json"):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            actions_data = data if isinstance(data, list) else [data]
            for action_data in actions_data:
                name = action_data.get('name')
                if name:
                    names.append(name)
        except Exception:
            continue
    return sorted(names)


class ActionDefinitions:
    ADVANCED_ACTIONS_AUTOMATIC = "Automatic"
    ADVANCED_ACTIONS_ON = "On"
    ADVANCED_ACTIONS_OFF = "Off"
    # Model families (as named by OpenRouter / NanoGPT) that are known to support tool calling
    TOOL_CALLING_MODEL_PREFIXES = ("anthropic/", "openai/", "google/", "x-ai/", "mistralai/", "deepseek/", "qwen/", "moonshotai/", "z-ai/", "claude", "gpt-", "gemini")

    @staticmethod
    def get_advanced_actions_config_value() -> ConfigValue:
        description = """With Advanced Actions, the LLM triggers in-game actions as tools, with details such as who, where or what (eg which items an NPC lets the player take, or where an NPC is going with the player). Some actions only exist this way.
                        Without them, only basic actions can be triggered, by the LLM starting its response with the action's name (eg 'Follow: Lead the way'), and without details.
                        Automatic: on for LLMs that are known to support tool calling (Claude, GPT, Gemini and other large models), off for others (eg local models). On / Off: always on or off.
                        Advanced Actions describe every available action to the LLM with each request, which adds to the size of requests (prompt caching keeps the cost of this low)."""
        options = [ActionDefinitions.ADVANCED_ACTIONS_AUTOMATIC, ActionDefinitions.ADVANCED_ACTIONS_ON, ActionDefinitions.ADVANCED_ACTIONS_OFF]
        return ConfigValueSelection("advanced_actions", "Advanced Actions", description, ActionDefinitions.ADVANCED_ACTIONS_AUTOMATIC, options)

    @staticmethod
    def get_legacy_advanced_actions_enabled_config_value() -> ConfigValue:
        # Replaced by `advanced_actions`. Still defined (hidden, and not used) so that a config.ini that has it is read without complaint
        return ConfigValueBool("advanced_actions_enabled", "Advanced Actions (old setting)", "Replaced by Advanced Actions.", False, is_hidden=True)

    @staticmethod
    def is_tool_calling_supported(llm_service: str, model: str) -> bool:
        """Whether the LLM is known to support tool calling, which Advanced Actions need"""
        service = str(llm_service or '').strip().lower()
        if service in ('anthropic', 'openai'):
            return True
        if service in ('openrouter', 'nanogpt'):
            return str(model or '').strip().lower().startswith(ActionDefinitions.TOOL_CALLING_MODEL_PREFIXES)
        return False # local services (KoboldCpp, textgenwebui) and custom URLs: depends on the model, so it is left to the user

    @staticmethod
    def resolve_advanced_actions(setting: str, llm_service: str, model: str) -> bool:
        if setting == ActionDefinitions.ADVANCED_ACTIONS_ON:
            return True
        if setting == ActionDefinitions.ADVANCED_ACTIONS_OFF:
            return False
        return ActionDefinitions.is_tool_calling_supported(llm_service, model)
    
    @staticmethod
    def get_disabled_actions_config_value() -> ConfigValue:
        action_names = _scan_action_names()
        description = """Which in-game actions NPCs can use in conversations. Actions in the `Allowed actions` list are available, those in the `Disabled actions` list are not.
                        Some actions can only be triggered when `Advanced Actions` is on (see above).
                        The `Default` button puts every action back in the list it is in by default.
                        To learn more about an action, see the associated JSON file in the data/actions/ folder."""
        default_disabled = [
            # absolve crimes for free, or move NPCs in ways that can break quests
            "AbsolveCrime",
            "CancelTravel",
            "ShareConversation",
            "Teleport",
        ]
        # Only include defaults that actually exist in the scanned action names
        valid_defaults = [name for name in default_disabled if name in action_names]
        return ConfigValueMultiSelection("disabled_actions", "NPC Actions", description, valid_defaults, action_names)


    @staticmethod
    def get_custom_function_model_config_value() -> ConfigValue:
        description = """Whether to call a separate tool-calling-capable LLM for advanced action handling (NPC verbal responses will still use the model chosen in the `Large Language Model` tab).
                        If enabled, please configure the tool-calling-capable LLM to connect to below.
                        If disabled, the model chosen in the `Large Language Model` tab will be used for both verbal responses and advanced action handling (if advanced actions are enabled)."""
        return ConfigValueBool("custom_function_model", "Custom Tool Calling Model", description, False, tags=[ConfigValueTag.advanced])

    @staticmethod
    def get_function_llm_api_config_value() -> ConfigValue:
        description = """Selects the LLM service to connect to (either local or via an API) that will handle NPC actions.
            Please ensure the selected model supports tool calling.
            If you are connecting to a local service (KoboldCpp, textgenwebui etc), please ensure that the service is running and a model is loaded. You can also enter a custom URL to connect to other LLM services that provide an OpenAI compatible endpoint.
            After selecting a service, select the model using the option below. Press the *Update list* button to load a list of models available from the service.

            **If you are using an API (OpenAI, OpenRouter, etc) ensure you have the correct secret key set in `GPT_SECRET_KEY.txt` for the respective service you are using."""
        options = ["OpenRouter", "OpenAI", "NanoGPT", "KoboldCpp", "textgenwebui"]
        return ConfigValueSelection("function_llm_api", "Custom Tool Calling LLM service", description, "OpenRouter", options, allows_free_edit=True, tags=[ConfigValueTag.advanced])
    
    @staticmethod
    def get_function_llm_model_config_value() -> ConfigValue:
        model_description = """Select the tool calling model to handle NPC actions. Press the *Update* button to load a list of models available from the service selected above.
                            The list does not provide all details about the models. For additional information please refer to the corresponding sites:
                            - OpenRouter: https://openrouter.ai/models?fmt=cards&supported_parameters=tools
                            - OpenAI: https://platform.openai.com/docs/models https://openai.com/api/pricing/"""
        return ConfigValueSelection("function_llm","Custom Tool Calling Model", model_description, "google/gemma-4-26b-a4b-it:free", ["Custom Model"], allows_values_not_in_options=True, tags=[ConfigValueTag.advanced])
    
    @staticmethod
    def get_function_llm_custom_token_count_config_value() -> ConfigValue:
        description = """If the model chosen is not recognized by Mantella, the token count for the given model will default to this number.
                    If this is not the correct token count for your chosen model, you can change it here.
                    Keep in mind that if this number is greater than the actual token count of the model, then Mantella will crash if a given conversation exceeds the model's token limit."""
        return ConfigValueInt("function_llm_custom_token_count","Custom Tool Calling Model Token Count", description, 4096, 4096, 9999999, tags=[ConfigValueTag.advanced])
    
    @staticmethod
    def get_function_llm_params_config_value() -> ConfigValue:
        value = """{
                        "max_tokens": 500,
                        "stop": ["#"]
                    }"""
        description = """Parameters passed as part of the request to the tool calling model.
                        The "tools" parameter is automatically added by Mantella and should not be included here.
                        A list of the most common parameters can be found here: https://openrouter.ai/docs/parameters.
                        Note that available parameters can vary per LLM provider."""
        return ConfigValueString("function_llm_params", "Custom Tool Calling Model Parameters", description, value, tags=[ConfigValueTag.advanced])