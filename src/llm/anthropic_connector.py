"""Connects Mantella directly to the Claude API (https://api.anthropic.com) using the official Anthropic SDK.

The rest of Mantella speaks the OpenAI chat format (messages, tools and streamed results). This module translates
between that format and the Claude Messages API, so that Claude can be used without going through OpenRouter,
with prompt caching applied the way the Claude API expects it.
"""
import json
import logging
import re
from collections import OrderedDict
from typing import Any, AsyncGenerator

logger = logging.getLogger("Mantella")

ANTHROPIC_BASE_URL = 'https://api.anthropic.com'
# A model ID in parentheses at the end of a model's display name, eg "Claude Haiku 5.5 (claude-haiku-5-5)"
MODEL_ID_IN_LABEL = re.compile(r'\((claude-[^()\s]+)\)\s*$')


class AnthropicConnector:
    # Thinking counts towards max_tokens on Claude models, so room for it is added on top of the response length the user configured
    THINKING_HEADROOM_TOKENS = 2048
    DEFAULT_MAX_TOKENS = 250
    # Dialogue is short and latency-sensitive, so the lowest effort is used unless set otherwise via the "effort" LLM parameter
    DEFAULT_EFFORT = 'low'
    # Models for which the API can hand a request declined by the model's safety classifiers to another Claude model
    REFUSAL_FALLBACK_MODEL_PREFIXES = ('claude-fable-5-2', 'claude-fable-5-1', 'claude-opus-5-5', 'claude-opus-5', 'claude-sonnet-5-5')
    REFUSAL_FALLBACK_BETA = 'server-side-fallback-2026-07-01'
    FIRST_MESSAGE_PLACEHOLDER = '(The conversation begins.)'
    # Only the latest turn that called tools is ever continued. A few are kept for conversations that run at the same time
    REMEMBERED_TOOL_TURNS = 5

    def __init__(self, api_key: str | None, timeout: float = 60.0, max_retries: int = 2) -> None:
        self.__api_key = api_key
        self.__timeout = timeout
        self.__max_retries = max_retries
        # Assistant turns that called tools, by the id of their first tool call: their unmodified content (including thinking blocks)
        # and the system prompt, tools and messages of the request that produced them.
        # A thinking block is only accepted in the conversation it was made in, so the request that returns the results of the tools
        # has to start with exactly that system prompt, those tools and those messages
        self.__tool_turns: OrderedDict[str, dict[str, Any]] = OrderedDict()

    @staticmethod
    def is_applicable(base_url: str) -> bool:
        return (base_url or '').strip().lower().rstrip('/').startswith(ANTHROPIC_BASE_URL)

    @staticmethod
    def get_model_id(model: str) -> str:
        """Returns the ID of a Claude model out of the ways it can be written in the settings:
        "claude-haiku-5-5", "anthropic/claude-haiku-5-5" (OpenRouter style) or "Claude Haiku 5.5 (claude-haiku-5-5)" (as model lists used to show it)"""
        model = (model or '').split(' |')[0].strip()
        labeled = MODEL_ID_IN_LABEL.search(model)
        if labeled:
            model = labeled.group(1)
        return model.split('/')[-1]

    # ---------------------------------------------------------------- requests

    async def stream(self, model: str, openai_messages: list[dict[str, Any]], request_params: dict[str, Any] | None,
                     tools: list[dict[str, Any]] | None, caching_enabled: bool) -> AsyncGenerator[tuple[str, str | list], None]:
        """Streams a response, yielding ("content", text) for text as it arrives and ("tool_calls", [...]) in the OpenAI format at the end"""
        import anthropic

        request = self.build_request(model, openai_messages, request_params, tools, caching_enabled)
        logger.debug(f'Claude request: {self.describe_request(request)}')
        final_message = None
        async with anthropic.AsyncAnthropic(api_key=self.__api_key, timeout=self.__timeout, max_retries=self.__max_retries) as client:
            while final_message is None:
                try:
                    async with self.__get_messages_api(client, request).stream(**request) as stream:
                        async for text in stream.text_stream:
                            if text:
                                yield ("content", text)
                        final_message = await stream.get_final_message()
                except anthropic.BadRequestError as e:
                    # Claude rejects thinking blocks it does not recognize before it writes anything, so the request can be sent again
                    if not self.is_thinking_block_error(e) or not self.remove_thinking_blocks(request):
                        raise
                    logger.warning('Claude did not accept its earlier reasoning for this response. Asking again without it')

        self.__log_usage(final_message)
        self.__warn_about_stop_reason(final_message)
        if request.get('tools') and 'tool_choice' not in request:
            logger.log(23, f'Claude response with {len(request["tools"])} tools on offer: {self.describe_response(final_message)}')
        tool_calls = self.__get_tool_calls(final_message, request)
        if tool_calls:
            logger.debug(f'Claude tool calls: {json.dumps([tool_call["function"] for tool_call in tool_calls])}')
            yield ("tool_calls", tool_calls)

    @staticmethod
    def describe_request(request: dict[str, Any]) -> str:
        """The outline of a request for the verbose log (not its texts, which the log already has)"""
        messages = request.get('messages', [])
        blocks = [f"{message.get('role')}: {'+'.join(str(block.get('type')) for block in message.get('content', []) if isinstance(block, dict))}" for message in messages[-4:]]
        return (f"model {request.get('model')}, effort {request.get('output_config', {}).get('effort')}, up to {request.get('max_tokens')} tokens, "
                f"{len(messages)} messages (last: {'; '.join(blocks)}), "
                f"tools: {', '.join(str(tool.get('name')) for tool in request.get('tools', [])) or 'none'}"
                f"{', tool use turned off for this response' if request.get('tool_choice', {}).get('type') == 'none' else ''}")

    @staticmethod
    def describe_response(message) -> str:
        """What a response consists of, for the log: eg "text, tool call (PermitTaking), ended by tool_use" """
        parts: list[str] = []
        for block in getattr(message, 'content', None) or []:
            block_type = getattr(block, 'type', '')
            if block_type == 'tool_use':
                parts.append(f"tool call ({getattr(block, 'name', '')})")
            elif block_type in ('thinking', 'redacted_thinking'):
                parts.append('reasoning')
            elif block_type:
                parts.append(block_type)
        return f"{', '.join(parts) or 'nothing'}, ended by {getattr(message, 'stop_reason', None)}"

    @staticmethod
    def is_thinking_block_error(error: Exception) -> bool:
        text = str(error).lower()
        return 'thinking' in text and ('signature' in text or 'block' in text)

    @staticmethod
    def remove_thinking_blocks(request: dict[str, Any]) -> bool:
        """Removes Claude's reasoning from the messages of a request. Returns whether there was any"""
        removed = False
        messages: list[dict[str, Any]] = []
        for message in request.get('messages', []):
            content = message.get('content')
            if message.get('role') == 'assistant' and isinstance(content, list):
                kept = [block for block in content if block.get('type') not in ('thinking', 'redacted_thinking')]
                if len(kept) != len(content):
                    removed = True
                    message = {**message, 'content': kept}
            messages.append(message)
        request['messages'] = messages
        return removed

    def complete(self, model: str, openai_messages: list[dict[str, Any]], request_params: dict[str, Any] | None, caching_enabled: bool) -> str | None:
        """Returns the full text of a response (used for eg conversation summaries)"""
        import anthropic

        request = self.build_request(model, openai_messages, request_params, None, caching_enabled)
        with anthropic.Anthropic(api_key=self.__api_key, timeout=max(self.__timeout, 120.0), max_retries=self.__max_retries) as client:
            message = self.__get_messages_api(client, request).create(**request)

        self.__log_usage(message)
        self.__warn_about_stop_reason(message)
        text = ''.join(block.text for block in message.content if block.type == 'text')
        return text or None

    @staticmethod
    def __get_messages_api(client, request: dict[str, Any]):
        # refusal fallbacks are a beta feature, served by the beta endpoint
        return client.beta.messages if 'betas' in request else client.messages

    def build_request(self, model: str, openai_messages: list[dict[str, Any]], request_params: dict[str, Any] | None,
                      tools: list[dict[str, Any]] | None, caching_enabled: bool) -> dict[str, Any]:
        """Builds the arguments of a Claude Messages API request out of an OpenAI style request"""
        params = dict(request_params or {})
        model = self.get_model_id(model)
        system_text, messages, tool_turn_position = self.__convert(openai_messages)
        tool_turn = self.__get_pending_tool_turn(openai_messages) if tool_turn_position is not None else None

        try:
            response_tokens = int(params.get('max_tokens', self.DEFAULT_MAX_TOKENS))
        except (TypeError, ValueError):
            response_tokens = self.DEFAULT_MAX_TOKENS

        request: dict[str, Any] = {
            'model': model,
            'max_tokens': response_tokens + self.THINKING_HEADROOM_TOKENS,
            'messages': messages,
            'output_config': {'effort': str(params.get('effort', self.DEFAULT_EFFORT))},
        }
        if isinstance(params.get('thinking'), dict):
            request['thinking'] = params['thinking']

        if system_text:
            system_block: dict[str, Any] = {'type': 'text', 'text': system_text}
            if caching_enabled:
                # The system prompt only changes when the NPCs in the conversation change. Its own breakpoint keeps it
                # cached no matter what happens to the conversation history after it
                system_block['cache_control'] = {'type': 'ephemeral', 'ttl': '1h'}
            request['system'] = [system_block]
        if caching_enabled:
            # Automatic caching of the growing conversation: each request reads what the previous one wrote
            request['cache_control'] = {'type': 'ephemeral'}

        stop = params.get('stop')
        if isinstance(stop, str):
            stop = [stop]
        if isinstance(stop, list):
            stop_sequences = [s for s in stop if isinstance(s, str) and s.strip()] # whitespace-only stop sequences are rejected
            if stop_sequences:
                request['stop_sequences'] = stop_sequences

        claude_tools = self.convert_tools(tools)
        if claude_tools:
            request['tools'] = claude_tools

        if tool_turn and tool_turn.get('model') == model:
            # The results of tools are being returned: continue the request that called them, exactly as it was sent.
            # What changed since then (eg the tools having been taken away to get a spoken response) would make Claude reject the turn
            request['messages'] = list(tool_turn['messages']) + messages[tool_turn_position:]
            for key in ('system', 'tools'):
                if key in tool_turn:
                    request[key] = tool_turn[key]
                else:
                    request.pop(key, None)
            if not claude_tools and 'tools' in request:
                request['tool_choice'] = {'type': 'none'} # the tools stay listed, but this response has to be spoken

        if params.get('refusal_fallback', True) and model.startswith(self.REFUSAL_FALLBACK_MODEL_PREFIXES):
            request['betas'] = [self.REFUSAL_FALLBACK_BETA]
            request['fallbacks'] = 'default'

        # Sampling parameters (temperature, top_p, ...) and other OpenAI / OpenRouter specific parameters are not sent:
        # current Claude models reject them
        return request

    # ---------------------------------------------------------------- conversions

    def convert_messages(self, openai_messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        """Converts OpenAI style messages into the system prompt and the messages of a Claude request"""
        system_text, messages, _ = self.__convert(openai_messages)
        return system_text, messages

    def __convert(self, openai_messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], int | None]:
        """Like convert_messages, and also returns where in the messages the turn is whose tool calls are being answered (if it could be passed back unchanged)"""
        system_parts: list[str] = []
        messages: list[dict[str, Any]] = []
        last_tool_turn_index = self.__get_index_of_pending_tool_turn(openai_messages)
        tool_turn_position: int | None = None

        for index, message in enumerate(openai_messages):
            role = message.get('role')
            content = message.get('content')

            if role == 'system':
                text = self.__get_text(content)
                if not messages:
                    if text:
                        system_parts.append(text)
                elif text: # an instruction in the middle of the conversation
                    self.__append(messages, 'user', [{'type': 'text', 'text': f'[{text}]'}])
            elif role == 'tool':
                self.__append(messages, 'user', [{
                    'type': 'tool_result',
                    'tool_use_id': str(message.get('tool_call_id', '')),
                    'content': self.__get_text(content) or 'Done.',
                }])
            elif role == 'assistant':
                original_blocks = self.__get_original_blocks(message) if index == last_tool_turn_index else None
                blocks = original_blocks or self.__convert_assistant_message(message)
                if blocks:
                    if original_blocks:
                        tool_turn_position = len(messages)
                    messages.append({'role': 'assistant', 'content': blocks})
            else:
                blocks = self.__convert_content(content)
                if blocks:
                    self.__append(messages, 'user', blocks)

        # Claude expects the conversation to start with a user message (which eg conversations between NPCs do not)
        if not messages or messages[0]['role'] != 'user':
            messages.insert(0, {'role': 'user', 'content': [{'type': 'text', 'text': self.FIRST_MESSAGE_PLACEHOLDER}]})
            if tool_turn_position is not None:
                tool_turn_position += 1
        return '\n\n'.join(system_parts), messages, tool_turn_position

    @staticmethod
    def __append(messages: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]) -> None:
        """Adds content to the conversation, merging it into the previous message if that has the same role.
        All results of the tools called in one turn have to be returned in a single user message"""
        if messages and messages[-1]['role'] == role:
            messages[-1]['content'].extend(blocks)
        else:
            messages.append({'role': role, 'content': list(blocks)})

    @staticmethod
    def __get_index_of_pending_tool_turn(openai_messages: list[dict[str, Any]]) -> int | None:
        """The index of the assistant message whose tool calls are being answered by this request, if there is one"""
        for index in range(len(openai_messages) - 1, -1, -1):
            role = openai_messages[index].get('role')
            if role == 'tool':
                continue
            if role == 'assistant' and openai_messages[index].get('tool_calls') and index < len(openai_messages) - 1:
                return index
            return None
        return None

    def __get_tool_turn(self, message: dict[str, Any]) -> dict[str, Any] | None:
        tool_calls = message.get('tool_calls') or []
        return self.__tool_turns.get(str(tool_calls[0].get('id', ''))) if tool_calls else None

    def __get_pending_tool_turn(self, openai_messages: list[dict[str, Any]]) -> dict[str, Any] | None:
        index = self.__get_index_of_pending_tool_turn(openai_messages)
        return self.__get_tool_turn(openai_messages[index]) if index is not None else None

    def __get_original_blocks(self, message: dict[str, Any]) -> list[dict[str, Any]] | None:
        tool_turn = self.__get_tool_turn(message)
        return [dict(block) for block in tool_turn['blocks']] if tool_turn else None

    def __convert_assistant_message(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        tool_calls = message.get('tool_calls') or []
        blocks: list[dict[str, Any]] = []
        text = self.__get_text(message.get('content'))
        if text.strip():
            blocks.append({'type': 'text', 'text': text})
        for tool_call in tool_calls:
            function = tool_call.get('function', {})
            try:
                arguments = json.loads(function.get('arguments') or '{}')
            except (TypeError, ValueError):
                arguments = {}
            blocks.append({
                'type': 'tool_use',
                'id': str(tool_call.get('id', '')),
                'name': str(function.get('name', '')),
                'input': arguments if isinstance(arguments, dict) else {},
            })
        return blocks

    @staticmethod
    def __get_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return '\n'.join(str(part.get('text', '')) for part in content if isinstance(part, dict) and part.get('type') == 'text')
        return '' if content is None else str(content)

    @staticmethod
    def __convert_content(content: Any) -> list[dict[str, Any]]:
        """Converts the content of a user message (text and images) into Claude content blocks"""
        if isinstance(content, str):
            return [{'type': 'text', 'text': content}] if content.strip() else []
        if not isinstance(content, list):
            return [{'type': 'text', 'text': str(content)}] if content else []

        blocks: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get('type') == 'text' and str(part.get('text', '')).strip():
                blocks.append({'type': 'text', 'text': str(part['text'])})
            elif part.get('type') == 'image_url':
                image_url = part.get('image_url')
                url = image_url.get('url', '') if isinstance(image_url, dict) else str(image_url or '')
                if url.startswith('data:') and ';base64,' in url:
                    media_type, data = url[len('data:'):].split(';base64,', 1)
                    blocks.append({'type': 'image', 'source': {'type': 'base64', 'media_type': media_type or 'image/jpeg', 'data': data}})
                elif url:
                    blocks.append({'type': 'image', 'source': {'type': 'url', 'url': url}})
        # images go before the text that refers to them
        return [b for b in blocks if b['type'] == 'image'] + [b for b in blocks if b['type'] != 'image']

    @staticmethod
    def convert_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """Converts OpenAI style function definitions into Claude tool definitions"""
        claude_tools: list[dict[str, Any]] = []
        for tool in tools or []:
            function = tool.get('function', tool)
            name = function.get('name')
            if not name:
                continue
            claude_tools.append({
                'name': name,
                'description': function.get('description', ''),
                'input_schema': function.get('parameters') or {'type': 'object', 'properties': {}},
            })
        return claude_tools

    def __get_tool_calls(self, message, request: dict[str, Any]) -> list[dict[str, Any]]:
        """Returns the tools Claude wants to call in the OpenAI format, and remembers the turn so that it can be passed back unchanged"""
        tool_calls: list[dict[str, Any]] = []
        for block in message.content:
            if block.type == 'tool_use':
                tool_calls.append({
                    'id': block.id,
                    'type': 'function',
                    'function': {'name': block.name, 'arguments': json.dumps(block.input or {})},
                })
        if tool_calls:
            tool_turn: dict[str, Any] = {
                'blocks': [block.model_dump(exclude_none=True) for block in message.content],
                'model': request.get('model'),
                'messages': list(request.get('messages', [])),
            }
            for key in ('system', 'tools'):
                if key in request:
                    tool_turn[key] = request[key]
            self.__tool_turns[tool_calls[0]['id']] = tool_turn
            while len(self.__tool_turns) > self.REMEMBERED_TOOL_TURNS:
                self.__tool_turns.popitem(last=False)
        return tool_calls

    # ---------------------------------------------------------------- reporting

    @staticmethod
    def __log_usage(message) -> None:
        usage = getattr(message, 'usage', None)
        if not usage:
            return
        cache_read = getattr(usage, 'cache_read_input_tokens', 0) or 0
        cache_written = getattr(usage, 'cache_creation_input_tokens', 0) or 0
        logger.debug(f'Claude usage: {usage.input_tokens} input tokens, {usage.output_tokens} output tokens, '
                     f'{cache_read} read from cache, {cache_written} written to cache')

    @staticmethod
    def __warn_about_stop_reason(message) -> None:
        stop_reason = getattr(message, 'stop_reason', None)
        if stop_reason == 'refusal':
            details = getattr(message, 'stop_details', None)
            category = getattr(details, 'category', None)
            logger.warning(f"Claude declined to respond to this request{f' (category: {category})' if category else ''}. Try rephrasing, or select a different model")
        elif stop_reason == 'max_tokens':
            logger.warning('The response of Claude was cut off because it reached the maximum response length. Increase "max_tokens" in `Large Language Model`->`Parameters` in the Mantella UI if this happens often')

    @staticmethod
    def get_models(api_key: str) -> list[tuple[str, str, int | None]]:
        """Returns the available Claude models as (display name, model id, context size)"""
        import anthropic
        with anthropic.Anthropic(api_key=api_key, timeout=20.0) as client:
            return [(model.display_name, model.id, getattr(model, 'max_input_tokens', None)) for model in client.models.list()]
