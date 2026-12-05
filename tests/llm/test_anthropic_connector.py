import json
from types import SimpleNamespace
from src.llm.anthropic_connector import AnthropicConnector


def test_is_applicable():
    assert AnthropicConnector.is_applicable('https://api.anthropic.com')
    assert AnthropicConnector.is_applicable('https://api.anthropic.com/v1/')
    assert not AnthropicConnector.is_applicable('https://openrouter.ai/api/v1')
    assert not AnthropicConnector.is_applicable('')


def test_convert_messages_extracts_system_prompt():
    system, messages = AnthropicConnector(None).convert_messages([
        {'role': 'system', 'content': 'You are Ralof.'},
        {'role': 'user', 'content': 'Hello'},
        {'role': 'assistant', 'content': 'Hail, friend.'},
        {'role': 'user', 'content': 'Where are we?'},
    ])
    assert system == 'You are Ralof.'
    assert [m['role'] for m in messages] == ['user', 'assistant', 'user']
    assert messages[0]['content'] == [{'type': 'text', 'text': 'Hello'}]


def test_conversation_always_starts_with_user_message():
    _, messages = AnthropicConnector(None).convert_messages([
        {'role': 'system', 'content': 'A conversation between NPCs.'},
        {'role': 'assistant', 'content': 'Lydia: Quiet night.'},
    ])
    assert messages[0]['role'] == 'user'
    assert messages[1] == {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Lydia: Quiet night.'}]}


def test_convert_messages_with_image():
    _, messages = AnthropicConnector(None).convert_messages([
        {'role': 'user', 'content': [
            {'type': 'text', 'text': 'What do you see?'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,QUJD', 'detail': 'low'}},
        ]},
    ])
    assert messages[0]['content'] == [
        {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': 'QUJD'}},
        {'type': 'text', 'text': 'What do you see?'},
    ]


def test_convert_messages_with_tool_calls_and_results():
    _, messages = AnthropicConnector(None).convert_messages([
        {'role': 'user', 'content': 'Follow me.'},
        {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'call_1', 'type': 'function', 'function': {'name': 'follow', 'arguments': '{"target": "player"}'}},
            {'id': 'call_2', 'type': 'function', 'function': {'name': 'wave', 'arguments': ''}},
        ]},
        {'role': 'tool', 'tool_call_id': 'call_1', 'content': 'Now following.'},
        {'role': 'tool', 'tool_call_id': 'call_2', 'content': ''},
    ])
    assert messages[1]['content'] == [
        {'type': 'tool_use', 'id': 'call_1', 'name': 'follow', 'input': {'target': 'player'}},
        {'type': 'tool_use', 'id': 'call_2', 'name': 'wave', 'input': {}},
    ]
    # the results of all tools called in one turn are returned in a single user message
    assert messages[2]['role'] == 'user'
    assert [b['tool_use_id'] for b in messages[2]['content']] == ['call_1', 'call_2']
    assert messages[2]['content'][1]['content'] == 'Done.'
    assert len(messages) == 3


def test_tool_turn_is_replayed_unchanged_while_its_results_are_returned():
    connector = AnthropicConnector(None)
    thinking = SimpleNamespace(type='thinking', model_dump=lambda exclude_none=True: {'type': 'thinking', 'thinking': '', 'signature': 'sig'})
    tool_use = SimpleNamespace(type='tool_use', id='toolu_1', name='follow', input={'target': 'player'},
                               model_dump=lambda exclude_none=True: {'type': 'tool_use', 'id': 'toolu_1', 'name': 'follow', 'input': {'target': 'player'}})
    tool_calls = connector._AnthropicConnector__get_tool_calls(SimpleNamespace(content=[thinking, tool_use]), {'model': 'claude-haiku-5-5', 'messages': []})
    assert tool_calls == [{'id': 'toolu_1', 'type': 'function', 'function': {'name': 'follow', 'arguments': json.dumps({'target': 'player'})}}]

    history = [
        {'role': 'user', 'content': 'Follow me.'},
        {'role': 'assistant', 'content': None, 'tool_calls': tool_calls},
        {'role': 'tool', 'tool_call_id': 'toolu_1', 'content': 'Now following.'},
    ]
    _, messages = connector.convert_messages(history)
    assert messages[1]['content'][0] == {'type': 'thinking', 'thinking': '', 'signature': 'sig'}

    # once the conversation has moved on, the turn is sent without its thinking blocks
    _, messages = connector.convert_messages(history + [{'role': 'assistant', 'content': 'Lead the way.'}, {'role': 'user', 'content': 'Good.'}])
    assert [b['type'] for b in messages[1]['content']] == ['tool_use']


def _call_tool(connector: AnthropicConnector, request: dict) -> list[dict]:
    """Lets Claude answer a request with reasoning and a tool call"""
    thinking = SimpleNamespace(type='thinking', model_dump=lambda exclude_none=True: {'type': 'thinking', 'thinking': '', 'signature': 'sig'})
    tool_use = SimpleNamespace(type='tool_use', id='toolu_1', name='tell_name', input={'name': 'Aranwe'},
                               model_dump=lambda exclude_none=True: {'type': 'tool_use', 'id': 'toolu_1', 'name': 'tell_name', 'input': {'name': 'Aranwe'}})
    return connector._AnthropicConnector__get_tool_calls(SimpleNamespace(content=[thinking, tool_use]), request)


def test_request_after_tool_call_continues_the_request_that_called_the_tool():
    """Claude only accepts its reasoning back in the conversation it was made in: same system prompt, same tools, same earlier messages"""
    connector = AnthropicConnector(None)
    tools = [{'type': 'function', 'function': {'name': 'tell_name', 'description': 'Tell your name', 'parameters': {'type': 'object', 'properties': {}}}}]
    first_history = [
        {'role': 'system', 'content': 'You are Fisherman.'},
        {'role': 'user', 'content': 'What is your name?'},
    ]
    first_request = connector.build_request('claude-haiku-5-5', first_history, {}, tools, caching_enabled=True)
    tool_calls = _call_tool(connector, first_request)

    # by the time the results are returned the NPC was renamed, the player's message was reworded and the tools were taken away
    second_history = [
        {'role': 'system', 'content': 'You are Aranwe.'},
        {'role': 'user', 'content': 'What is your name? (Aranwe told their name)'},
        {'role': 'assistant', 'content': None, 'tool_calls': tool_calls},
        {'role': 'tool', 'tool_call_id': 'toolu_1', 'content': 'Done.'},
    ]
    second_request = connector.build_request('claude-haiku-5-5', second_history, {}, None, caching_enabled=True)

    assert second_request['system'] == first_request['system']
    assert second_request['tools'] == first_request['tools']
    assert second_request['tool_choice'] == {'type': 'none'}
    assert second_request['messages'][:1] == first_request['messages']
    assert [block['type'] for block in second_request['messages'][1]['content']] == ['thinking', 'tool_use']
    assert second_request['messages'][2] == {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'Done.'}]}
    assert len(second_request['messages']) == 3

    # the next exchange is an ordinary request again
    third_history = second_history + [{'role': 'assistant', 'content': 'Aranwe.'}, {'role': 'user', 'content': 'Nice to meet you.'}]
    third_request = connector.build_request('claude-haiku-5-5', third_history, {}, tools, caching_enabled=True)
    assert third_request['system'][0]['text'] == 'You are Aranwe.'
    assert 'tool_choice' not in third_request
    assert [block['type'] for block in third_request['messages'][1]['content']] == ['tool_use']


def test_request_after_tool_call_of_another_model_is_built_normally():
    connector = AnthropicConnector(None)
    tools = [{'type': 'function', 'function': {'name': 'tell_name', 'parameters': {'type': 'object', 'properties': {}}}}]
    history = [{'role': 'user', 'content': 'What is your name?'}]
    tool_calls = _call_tool(connector, connector.build_request('claude-haiku-5-5', history, {}, tools, caching_enabled=False))
    history = history + [{'role': 'assistant', 'content': None, 'tool_calls': tool_calls}, {'role': 'tool', 'tool_call_id': 'toolu_1', 'content': 'Done.'}]
    request = connector.build_request('claude-sonnet-5-5', history, {}, None, caching_enabled=False)
    assert 'tools' not in request and 'tool_choice' not in request


def test_remove_thinking_blocks():
    request = {'messages': [
        {'role': 'user', 'content': [{'type': 'text', 'text': 'Hi'}]},
        {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': '', 'signature': 'sig'}, {'type': 'tool_use', 'id': 'toolu_1', 'name': 'follow', 'input': {}}]},
    ]}
    assert AnthropicConnector.remove_thinking_blocks(request)
    assert request['messages'][1]['content'] == [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'follow', 'input': {}}]
    assert not AnthropicConnector.remove_thinking_blocks(request)
    assert AnthropicConnector.is_thinking_block_error(Exception("messages.1.content.0: Invalid `signature` in `thinking` block."))
    assert not AnthropicConnector.is_thinking_block_error(Exception('max_tokens: must be greater than 0'))


def test_build_request():
    connector = AnthropicConnector(None)
    request = connector.build_request(
        'anthropic/claude-haiku-5-5',
        [{'role': 'system', 'content': 'You are Ralof.'}, {'role': 'user', 'content': 'Hello'}],
        {'max_tokens': 250, 'temperature': 1.0, 'stop': ['#', ' '], 'effort': 'medium'},
        [{'type': 'function', 'function': {'name': 'follow', 'description': 'Follow the player', 'parameters': {'type': 'object', 'properties': {}}}}],
        caching_enabled=True)

    assert request['model'] == 'claude-haiku-5-5'
    assert request['max_tokens'] == 250 + AnthropicConnector.THINKING_HEADROOM_TOKENS
    assert request['output_config'] == {'effort': 'medium'}
    assert request['system'] == [{'type': 'text', 'text': 'You are Ralof.', 'cache_control': {'type': 'ephemeral', 'ttl': '1h'}}]
    assert request['cache_control'] == {'type': 'ephemeral'}
    assert request['stop_sequences'] == ['#']
    assert request['tools'] == [{'name': 'follow', 'description': 'Follow the player', 'input_schema': {'type': 'object', 'properties': {}}}]
    assert 'temperature' not in request
    assert 'fallbacks' not in request # no server-side refusal fallback for Haiku


def test_build_request_defaults():
    connector = AnthropicConnector(None)
    request = connector.build_request('claude-opus-5-5', [{'role': 'user', 'content': 'Hello'}], None, None, caching_enabled=False)
    assert request['output_config'] == {'effort': 'low'}
    assert 'system' not in request and 'cache_control' not in request and 'tools' not in request
    assert request['betas'] == [AnthropicConnector.REFUSAL_FALLBACK_BETA] and request['fallbacks'] == 'default'

    request = connector.build_request('claude-opus-5-5', [{'role': 'user', 'content': 'Hello'}], {'refusal_fallback': False}, None, caching_enabled=False)
    assert 'betas' not in request and 'fallbacks' not in request


def test_stream_asks_again_without_reasoning_that_claude_rejects(monkeypatch):
    import asyncio
    import anthropic
    import httpx

    sent_requests: list[dict] = []

    class FakeStream:
        def __init__(self, request: dict):
            self.request = request

        async def __aenter__(self):
            sent_requests.append(self.request)
            if any(block.get('type') == 'thinking' for message in self.request['messages'] for block in message['content']):
                response = httpx.Response(400, request=httpx.Request('POST', 'https://api.anthropic.com/v1/messages'))
                raise anthropic.BadRequestError('messages.1.content.0: Invalid `signature` in `thinking` block.', response=response, body=None)
            return self

        async def __aexit__(self, *args):
            return False

        @property
        def text_stream(self):
            async def texts():
                yield 'Aranwe.'
            return texts()

        async def get_final_message(self):
            return SimpleNamespace(content=[SimpleNamespace(type='text', text='Aranwe.')], usage=None, stop_reason='end_turn')

    class FakeClient:
        def __init__(self, **kwargs):
            self.messages = SimpleNamespace(stream=lambda **request: FakeStream(request))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(anthropic, 'AsyncAnthropic', FakeClient)
    connector = AnthropicConnector(None)
    history = [{'role': 'user', 'content': 'What is your name?'}]
    tool_calls = _call_tool(connector, connector.build_request('claude-haiku-5-5', history, {}, None, caching_enabled=False))
    history = history + [{'role': 'assistant', 'content': None, 'tool_calls': tool_calls}, {'role': 'tool', 'tool_call_id': 'toolu_1', 'content': 'Done.'}]

    async def collect():
        return [item async for item in connector.stream('claude-haiku-5-5', history, {}, None, caching_enabled=False)]

    assert asyncio.run(collect()) == [('content', 'Aranwe.')]
    assert len(sent_requests) == 2
    assert [block['type'] for block in sent_requests[1]['messages'][1]['content']] == ['tool_use']


def test_get_model_id():
    assert AnthropicConnector.get_model_id('claude-haiku-5-5') == 'claude-haiku-5-5'
    assert AnthropicConnector.get_model_id('anthropic/claude-haiku-5-5') == 'claude-haiku-5-5'
    assert AnthropicConnector.get_model_id('claude-haiku-5-5 | Claude Haiku 5.5 | Context: 1m') == 'claude-haiku-5-5'
    # how model lists showed Claude models before, which is what got saved to config.ini
    assert AnthropicConnector.get_model_id('Claude Haiku 5.5 (claude-haiku-5-5)') == 'claude-haiku-5-5'
    assert AnthropicConnector.get_model_id('Claude Haiku 5.5 (claude-haiku-5-5) | Context: 1m') == 'claude-haiku-5-5'
    request = AnthropicConnector(None).build_request('Claude Haiku 5.5 (claude-haiku-5-5)', [{'role': 'user', 'content': 'Hi'}], {}, None, caching_enabled=False)
    assert request['model'] == 'claude-haiku-5-5'


def test_describe_response():
    message = SimpleNamespace(stop_reason='tool_use', content=[
        SimpleNamespace(type='thinking'), SimpleNamespace(type='text', text='Help yourself.'), SimpleNamespace(type='tool_use', name='PermitTaking')])
    assert AnthropicConnector.describe_response(message) == 'reasoning, text, tool call (PermitTaking), ended by tool_use'
    assert AnthropicConnector.describe_response(SimpleNamespace(stop_reason='end_turn', content=[])) == 'nothing, ended by end_turn'


def test_describe_request():
    connector = AnthropicConnector(None)
    tools = [{'type': 'function', 'function': {'name': 'PermitTaking', 'parameters': {'type': 'object', 'properties': {}}}}]
    request = connector.build_request('claude-haiku-5-5', [{'role': 'system', 'content': 'You are Aranwe.'}, {'role': 'user', 'content': 'May I have a salmon?'}], {}, tools, caching_enabled=False)
    description = AnthropicConnector.describe_request(request)
    assert 'model claude-haiku-5-5' in description and '1 messages (last: user: text)' in description and description.endswith('tools: PermitTaking')
    assert 'May I have a salmon' not in description
