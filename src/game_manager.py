from typing import Any, Hashable
import regex
from src.config.definitions.llm_definitions import NarrationHandlingEnum
from src.games.equipment import Equipment, EquipmentItem
from src.games.external_character_info import external_character_info
from src.games.gameable import Gameable
from src.llm.sentence import Sentence
from src.output_manager import ChatManager
from src.remember.remembering import Remembering
from src.remember.summaries import Summaries
from src.config.config_loader import ConfigLoader
from src.llm.llm_client import LLMClient
from src.llm.summary_client import SummaryLLMClient
from src.conversation.conversation import Conversation
from src.conversation.context import Context
from src.character_manager import Character
import src.utils as utils
from src import runtime_state
from src.http.communication_constants import communication_constants as comm_consts
from src.stt.ptt_controller import PTTController
from src.conversation.npc_records import NpcRecords
from src.conversation.conversation_log import conversation_log
from src.stt.stt import Transcriber, ListeningCanceled
from src.actions.function_manager import FunctionManager
from src.random_llm_selector import RandomLLMSelector, LLMSelection
from src.llm.client_base import ClientBase

logger = utils.get_logger()


class CharacterDoesNotExist(Exception):
    """Exception raised when NPC name cannot be found in skyrim_characters.csv/fallout4_characters.csv"""
    pass


class GameStateManager:
    TOKEN_LIMIT_PERCENT: float = 0.45 # not used?
    WORLD_ID_CLEANSE_REGEX: regex.Pattern = regex.compile('[^A-Za-z0-9]+')

    @utils.time_it
    def __init__(self, game: Gameable, chat_manager: ChatManager, config: ConfigLoader, language_info: dict[Hashable, str], client: LLMClient, summary_client: SummaryLLMClient | None = None):
        self.__game: Gameable = game
        self.__config: ConfigLoader = config
        self.__language_info: dict[Hashable, str] = language_info
        self.__client: LLMClient = client
        self.__chat_manager: ChatManager = chat_manager
        self.__rememberer: Remembering = Summaries(game, config, client, language_info['language'], summary_client)
        self.__talk: Conversation | None = None
        self.__mic_input: bool = False
        self.__mic_ptt: bool = False # push-to-talk
        self.__stt: Transcriber | None = None
        self.__first_line: bool = True
        self.__automatic_greeting: bool = config.automatic_greeting
        self.__conv_has_narrator: bool = config.narration_handling == NarrationHandlingEnum.USE_NARRATOR
        self.__should_reload: bool = False
        self.__conversation_play_session: Any = None # see is_from_another_play_session
        self.__names_restored_in_game: dict[str, str] = {} # NPCs (by ref ID) whose given name the game was told again, see __get_speaker_name_for_game
        self.__chat_manager.clear_per_character_client_cache()
        self.__random_selector = RandomLLMSelector()
        if PTTController.load_saved_settings(config.save_folder, config.ptt_enabled, config.ptt_hotkey)[0]:
            # With push-to-talk, start recording key presses right away rather than from the first conversation on,
            # so that a conversation can be started by talking to an NPC (free-flow)
            try:
                self.__stt = Transcriber(config)
                self.__stt.start_idle_capture()
            except Exception as e:
                logger.warning(f'Could not set up push-to-talk before the first conversation: {e}')
                self.__stt = None


    def shutdown(self) -> None:
        """Releases what this manager holds on to. Called when it is replaced, eg after a settings change"""
        if self.__stt:
            self.__stt.stop_idle_capture()

    def cancel_listening(self) -> None:
        """Calls off a request that is waiting for the player to speak, so that the next request can be handled"""
        if self.__stt:
            self.__stt.cancel_waiting()

    def clear_listening_cancel(self) -> None:
        if self.__stt:
            self.__stt.clear_cancel_waiting()

    def set_push_to_talk(self, enabled: bool, key: str) -> None:
        """Applies the push-to-talk settings reported by the game"""
        if enabled and not self.__stt:
            try:
                self.__stt = Transcriber(self.__config) # starts from the saved settings, which are the ones passed in here
            except Exception as e:
                logger.warning(f'Could not set up push-to-talk: {e}')
                self.__stt = None
        if self.__stt:
            self.__stt.set_push_to_talk(enabled, key)

    @property
    def is_conversation_active(self) -> bool:
        """Whether a conversation is currently running"""
        return self.__talk is not None

    @utils.time_it
    def start_conversation(self, input_json: dict[str, Any]) -> dict[str, Any]:
        if self.__talk: # a conversation that was not ended (eg because a save was loaded during it) -> close it and start a new one
            self.__end_open_conversation(input_json, None)

        self.__conversation_play_session = input_json.get(comm_consts.KEY_PLAYSESSION)
        world_id = "default"
        if input_json.__contains__(comm_consts.KEY_STARTCONVERSATION_WORLDID):
            world_id = input_json[comm_consts.KEY_STARTCONVERSATION_WORLDID]
            world_id = self.WORLD_ID_CLEANSE_REGEX.sub("", world_id)

        if input_json.__contains__(comm_consts.KEY_INPUTTYPE):
            self.process_stt_setup(input_json)
        
        conversation_client = self._build_random_conversation_client() or self.__client
        context_for_conversation = Context(world_id, self.__config, conversation_client, self.__rememberer, self.__language_info)
        runtime_state.set_conversation_active(True)
        self.__talk = Conversation(context_for_conversation, self.__chat_manager, self.__rememberer, conversation_client, self.__stt, self.__mic_input, self.__mic_ptt, self.__game)
        self.__update_context(input_json)
        # Free-flow: the player started the conversation by talking to the NPC, so they have the first word
        player_speaks_first = bool(input_json.get(comm_consts.KEY_STARTCONVERSATION_PLAYERSPEAKSFIRST, False)) and self.__mic_input
        if self.__stt:
            self.__stt.use_idle_capture_for_next_listen(player_speaks_first)
        if player_speaks_first:
            logger.log(23, 'Conversation started by the player speaking (free-flow)')
        else:
            self.__try_preload_voice_model()
        self.__talk.start_conversation(player_speaks_first)
            
        return {
            comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTTYPE_STARTCONVERSATIONCOMPLETED,
            comm_consts.KEY_STARTCONVERSATION_USENARRATOR: self.__conv_has_narrator}
    

    def _build_random_conversation_client(self) -> ClientBase | None:
        """Build a random LLM client for the conversation if random selection is enabled.

        Returns a new ClientBase if a random LLM was selected, or None to use the default.
        """
        if not self.__config.random_llm_enabled:
            return None

        fallback = LLMSelection(
            service=self.__config.llm_api,
            model=self.__config.llm,
            parameters=self.__config.llm_params or {},
        )
        selection = self.__random_selector.select(self.__config.random_llm_enabled, self.__config.random_llm_pool, fallback, self.__config.apply_model_profiles)
        if selection is None:
            return None

        logger.log(23, f"Using randomly selected LLM: {selection.service}/{selection.model}")
        random_client = ClientBase(
            selection.service,
            selection.model,
            selection.parameters,
            self.__config.custom_token_count,
            self.__config.claude_prompt_caching_enabled,
        )
        # Copy sub-clients from the main client so vision and tool-calling remain available
        random_client._image_client = getattr(self.__client, '_image_client', None)
        random_client._function_client = getattr(self.__client, '_function_client', None)
        random_client._vision_mode = random_client._determine_vision_mode()
        return random_client
        
    
    @utils.time_it
    def continue_conversation(self, input_json: dict[str, Any]) -> dict[str, Any]:
        if(not self.__talk ):
            return self.error_message("No running conversation.")
        
        # comm_consts.KEY_INPUTTYPE is passed when the mic settings have been changed in the MCM since beginning the conversation
        # If this happens, switch the STT settings to match the new input type
        if input_json.__contains__(comm_consts.KEY_INPUTTYPE):
            self.process_stt_setup(input_json)
        
        if self.__should_reload:
            self.__talk.reload_conversation()
            self.__should_reload = False

        topicInfoID: int = int(input_json.get(comm_consts.KEY_CONTINUECONVERSATION_TOPICINFOFILE,1))

        self.__update_context(input_json)

        if input_json.get(comm_consts.KEY_CONTINUECONVERSATION_SAYGOODBYE):
            logger.log(23, 'The player ended the conversation from the game. Saying goodbye...')
            self.__talk.initiate_end_sequence()

        if self.__talk.resume_after_interrupting_action():
            logger.log(23, "Resuming conversation after interrupting action result")

        while True:
            replyType, sentence_to_play = self.__talk.continue_conversation()
            if replyType == comm_consts.KEY_REQUESTTYPE_TTS:
                # Player input was detected mid-response: tell the game to cut the current voiceline
                # the game follows up with a player input request, which goes through player_input() normally
                # (setting __first_line = True) so the streamed first line is correctly muted in-game
                if self.__config.instant_interruption:
                    # With push-to-talk the interruption is a deliberate key press, so the game is asked to cut the NPC off right away.
                    # With an open mic the line is only cut once the new response starts, as the "speech" may turn out to be noise
                    stop_voiceline_now = self.__stt is not None and self.__stt.ptt_enabled
                    return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_INTERRUPTED, comm_consts.KEY_INTERRUPTED_STOP_VOICELINE: stop_voiceline_now}
                # Versions of the mod up to v0.14 do not know the "interrupted" reply and would stop responding.
                # Instead, the player's input is processed as part of this request: the reply is the same as that of a player input
                # request, after which the game carries on with the new response (which cuts the interrupted voiceline off in-game)
                logger.log(23, 'Player interrupted the response')
                return self.player_input(input_json, update_context=False)
            elif replyType == comm_consts.KEY_REPLYTYPE_NPCACTION:
                # Action-only response (no voiceline)
                if sentence_to_play and len(sentence_to_play.actions) > 0:
                    requires_response = FunctionManager.any_action_requires_response(sentence_to_play.actions)
                    
                    logger.log(23, f"Sending action-only response with {len(sentence_to_play.actions)} action(s), requires_response={requires_response}")
                    return {
                        comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_NPCACTION,
                        comm_consts.KEY_REPLYTYPE_NPCACTION: {
                            comm_consts.KEY_ACTOR_ACTIONS: sentence_to_play.actions,
                            comm_consts.KEY_ACTOR_ACTIONS_REQUIRE_RESPONSE: requires_response
                        }
                    }
                else:
                    # If no actions, continue to next iteration
                    continue
            else:
                reply: dict[str, Any] = {comm_consts.KEY_REPLYTYPE: replyType}
                break

        if sentence_to_play:
            if not sentence_to_play.error_message:
                self.__game.prepare_sentence_for_game(sentence_to_play, self.__talk.context, self.__config, topicInfoID, self.__first_line)            
                reply[comm_consts.KEY_REPLYTYPE_NPCTALK] = self.sentence_to_json(sentence_to_play, topicInfoID)
                self.__first_line = False

                if {'identifier': comm_consts.ACTION_RELOADCONVERSATION} in sentence_to_play.actions:
                    # Reload on next continue, but first inform the player that a reload will happen with the "gather thoughts" voiceline
                    self.__should_reload = True
            else:
                self.__talk.end()
                self.__talk = None # prevent the conversation from being ended (and summarized) a second time
                runtime_state.set_conversation_active(False)
                return self.error_message(sentence_to_play.error_message)        
        return reply

    @utils.time_it
    def player_input(self, input_json: dict[str, Any], update_context: bool = True) -> dict[str, Any]:
        if(not self.__talk ):
            return self.error_message("No running conversation.")
        
        self.__first_line = True
        
        player_text: str = input_json.get(comm_consts.KEY_REQUESTTYPE_PLAYERINPUT, '')
        if update_context:
            self.__update_context(input_json)
        try:
            updated_player_text, update_events, player_spoken_sentence = self.__talk.process_player_input(player_text)
        except ListeningCanceled:
            # Another request (eg ending the conversation) is waiting to be handled, and takes it from here
            logger.log(23, 'Stopped waiting for player input')
            return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_NPCTALK}
        if update_events:
            return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REQUESTTYPE_TTS, comm_consts.KEY_TRANSCRIBE: updated_player_text}

        cleaned_player_text = utils.clean_text(updated_player_text)
        npcs_in_conversation = self.__talk.context.npcs_in_conversation
        for action in self.__config.actions:
            # if the player response is just the name of an action, force the action to trigger
            if action.keyword.lower() == cleaned_player_text.lower().replace(' ','') and npcs_in_conversation.last_added_character:
                # Handle internal actions that don't go to the game
                if action.identifier == 'mantella_npc_listen':
                    # Set listen_requested flag so the next player turn has extended pause
                    pause_seconds = FunctionManager.get_action_pause_seconds('mantella_npc_listen')
                    self.__chat_manager.set_listen_requested(pause_seconds)
                    logger.log(23, f"Listen action triggered via keyword: Pause threshold increased to {pause_seconds} seconds for one turn")
                    break # Don't send to game
                
                if action.identifier == 'mantella_npc_vision':
                    # Enable vision for the next LLM call
                    self.__client.enable_vision_for_next_call()
                    logger.log(23, "Vision action triggered via keyword: Vision enabled for next LLM call")
                    break # Don't send to game
                
                # Note: the game ignores mantella_actor_speaker for actions and instead targets the last NPC to speak
                return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_NPCACTION,
                        comm_consts.KEY_REPLYTYPE_NPCACTION: {
                            'mantella_actor_speaker': npcs_in_conversation.last_added_character.name,
                            'mantella_actor_actions': [{'identifier': action.identifier}],
                            }
                        }

        # if the player response is not an action command, return a regular player reply type
        if player_spoken_sentence:
            topicInfoID: int = int(input_json.get(comm_consts.KEY_CONTINUECONVERSATION_TOPICINFOFILE,1))
            self.__game.prepare_sentence_for_game(player_spoken_sentence, self.__talk.context, self.__config, topicInfoID, self.__first_line)
            self.__first_line = False
            return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_NPCTALK, comm_consts.KEY_REPLYTYPE_NPCTALK: self.sentence_to_json(player_spoken_sentence, topicInfoID)}
        else:
            return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_NPCTALK}

    @staticmethod
    @utils.time_it
    def is_from_another_play_session(conversation_play_session: Any, request_play_session: Any) -> bool:
        """Whether a request comes from a game that has been loaded since the conversation started: the mod picks a new play session
        number each time a save is loaded. Unknown numbers (eg from older versions of the mod) never count as different"""
        if not isinstance(conversation_play_session, int) or not isinstance(request_play_session, int):
            return False
        if isinstance(conversation_play_session, bool) or isinstance(request_play_session, bool):
            return False
        return conversation_play_session != request_play_session

    def __end_open_conversation(self, input_json: dict[str, Any], end_timestamp: float | None) -> None:
        """Ends the open conversation. If a save has been loaded since it started, it belongs to the game that was left:
        it is not remembered, as it never happened in the game being played now"""
        if not self.__talk:
            return
        remember = not self.is_from_another_play_session(self.__conversation_play_session, input_json.get(comm_consts.KEY_PLAYSESSION))
        if not remember:
            names = [npc.name for npc in self.__talk.context.npcs_in_conversation.get_non_player_characters()]
            logger.log(23, f"A save was loaded during the conversation with {', '.join(n for n in names if n) or 'the NPCs'}: it is not added to their memories")
        self.__talk.end(end_timestamp, remember=remember)
        self.__talk = None
        self.__conversation_play_session = None
        runtime_state.set_conversation_active(False)

    def discard_conversation(self) -> None:
        """Drops the open conversation without saving it. Only for when ending it properly has failed: the next conversation
        must not find the broken one still open"""
        self.__talk = None
        self.__conversation_play_session = None
        runtime_state.set_conversation_active(False)
        if self.__stt:
            try:
                self.__stt.stop_listening()
                self.__stt.start_idle_capture()
            except Exception as e:
                logger.warning(f'Could not reset the mic after a conversation that failed to end: {e}')

    def end_conversation(self, input_json: dict[str, Any]) -> dict[str, Any]:
        if(self.__talk):
            # Extract end timestamp from game client
            end_timestamp = input_json.get(comm_consts.KEY_ENDCONVERSATION_TIMESTAMP, None)
            if input_json.get(comm_consts.KEY_ENDCONVERSATION_REASON) == comm_consts.ENDCONVERSATION_REASON_PLAYERLEFT:
                # the player walked away: the NPCs remember that, and can mind it (or not) the next time they meet the player
                self.__talk.note_player_walked_away()
            logger.debug(f"Ending the conversation (game time {end_timestamp}, reason: {input_json.get(comm_consts.KEY_ENDCONVERSATION_REASON) or 'none given'})")
            self.__end_open_conversation(input_json, end_timestamp)
            logger.debug("The conversation has ended")
            if self.__stt:
                self.__stt.start_idle_capture()

        logger.log(24, '\nConversations not starting when you select an NPC? See here:')
        logger.log(25, 'https://art-from-the-machine.github.io/Mantella/pages/issues_qna')
        logger.log(24, '\nWaiting for player to select an NPC...')
        return {comm_consts.KEY_REPLYTYPE: comm_consts.KEY_REPLYTYPE_ENDCONVERSATION}
    
    def process_stt_setup(self, input_json: dict[str, Any]):
        '''Process the STT setup (mic / text / push-to-talk) based on the settings passed in the input JSON'''
        if input_json[comm_consts.KEY_INPUTTYPE] in (comm_consts.KEY_INPUTTYPE_MIC, comm_consts.KEY_INPUTTYPE_PTT):
            self.__mic_input = True
            # only init Transcriber if mic input is enabled
            if not self.__stt:
                self.__stt = Transcriber(self.__config)
            # reset on every conversation, so that switching back from push-to-talk to open mic takes effect
            self.__mic_ptt = input_json[comm_consts.KEY_INPUTTYPE] == comm_consts.KEY_INPUTTYPE_PTT
        else:
            self.__mic_input = False
            if self.__stt:
                self.__stt.stop_idle_capture()
                self.__stt.stop_listening()
                self.__stt = None

    ####### JSON constructions #########

    @utils.time_it
    def character_to_json(self, character_to_jsonfy: Character) -> dict[str, Any]:
        return {
            comm_consts.KEY_ACTOR_BASEID: character_to_jsonfy.base_id,
            comm_consts.KEY_ACTOR_NAME: character_to_jsonfy.name,
        }
    
    @utils.time_it
    def sentence_to_json(self, sentence_to_prepare: Sentence, topicID: int) -> dict[str, Any]:
        speaker_name, actions = self.__get_speaker_name_for_game(sentence_to_prepare)
        if actions:
            logger.debug(f"Actions passed on to the game with a line of {speaker_name}: {actions}")
        json_dict = {
            comm_consts.KEY_ACTOR_SPEAKER: speaker_name,
            comm_consts.KEY_ACTOR_LINETOSPEAK: self.__abbreviate_text(sentence_to_prepare.text.strip()),
            comm_consts.KEY_ACTOR_ISNARRATION: sentence_to_prepare.is_narration,
            comm_consts.KEY_ACTOR_VOICEFILE: sentence_to_prepare.voice_file,
            comm_consts.KEY_ACTOR_DURATION: sentence_to_prepare.voice_line_duration,
            comm_consts.KEY_ACTOR_ACTIONS: actions,
            comm_consts.KEY_CONTINUECONVERSATION_TOPICINFOFILE: topicID
        }

        return json_dict
    
    def __get_speaker_name_for_game(self, sentence: Sentence) -> tuple[str, list]:
        """The name the game knows the speaker of a sentence by, and the actions to send along with the sentence.

        An NPC that gave themselves a name (see TellName) can still have their old name in the game, eg after loading a save from
        before they told it. The game finds the speaker by name, so their first sentence is sent under the name the game has for them,
        together with the action that makes the game use the given name from then on"""
        speaker = sentence.speaker
        actions = sentence.actions
        game_name = speaker.get_custom_character_value(comm_consts.KEY_ACTOR_GAME_NAME)
        if not isinstance(game_name, str) or not game_name or game_name == speaker.name or sentence.is_narration:
            return speaker.name, actions
        if self.__names_restored_in_game.get(speaker.ref_id) == speaker.name:
            return speaker.name, actions # the game was already told
        self.__names_restored_in_game[speaker.ref_id] = speaker.name
        logger.log(23, f"The game still knows {speaker.name} as '{game_name}'. Telling it their name")
        rename = {'identifier': comm_consts.ACTION_NPC_TELLNAME, 'arguments': {'source': [game_name], 'name': speaker.name}}
        return game_name, list(actions or []) + [rename]

    def __abbreviate_text(self, text_to_abbreviate: str) -> str:
        return self.__game.modify_sentence_text_for_game(text_to_abbreviate)

    ##### utils #######

    @utils.time_it
    def __update_context(self,  json: dict[str, Any]):
        if self.__talk:
            if json.__contains__(comm_consts.KEY_ACTORS):
                actors_in_json: list[Character] = []
                for actorJson in json[comm_consts.KEY_ACTORS]:
                    if comm_consts.KEY_ACTOR_BASEID in actorJson:
                        actor: Character | None = self.load_character(actorJson)                
                        if actor:
                            actors_in_json.append(actor)
                self.__talk.add_or_update_character(actors_in_json)
            
            location = None
            time = None
            game_days = None
            ingame_events = None
            weather = None
            npcs_nearby = None
            config_settings: dict[str, Any] | None = None
            custom_context_values: dict[str, Any] | None = None
            if json.__contains__(comm_consts.KEY_CONTEXT):
                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_LOCATION):
                    location: str = json[comm_consts.KEY_CONTEXT].get(comm_consts.KEY_CONTEXT_LOCATION, None)
                
                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_TIME):
                    time: int = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_TIME]

                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_GAMEDAYS):
                    game_days: float = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_GAMEDAYS]

                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_INGAMEEVENTS):
                    logger.log(23, f'Received in-game events: {json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_INGAMEEVENTS]}')
                    ingame_events: list[str] = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_INGAMEEVENTS]
                
                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_WEATHER):
                    weather = self.__game.get_weather_description(json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_WEATHER])

                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_NPCS_NEARBY):
                    npcs_nearby = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_NPCS_NEARBY]
                elif self.__talk and self.__talk.context.npcs_in_conversation.get_nearby_npc_names():
                    # The game leaves the list out when nobody else is in sight (anymore)
                    npcs_nearby = []

                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_CONFIG_SETTINGS):
                    config_settings = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_CONFIG_SETTINGS]

                if json[comm_consts.KEY_CONTEXT].__contains__(comm_consts.KEY_CONTEXT_CUSTOMVALUES):
                    custom_context_values = json[comm_consts.KEY_CONTEXT][comm_consts.KEY_CONTEXT_CUSTOMVALUES]

            self.__talk.update_context(location, time, ingame_events, weather, npcs_nearby, custom_context_values, config_settings, game_days)
    
    @utils.time_it
    def load_character(self, json: dict[str, Any]) -> Character | None:
        try:
            base_id: str = utils.convert_to_skyrim_hex_format(str(json[comm_consts.KEY_ACTOR_BASEID]))
            ref_id: str = utils.convert_to_skyrim_hex_format(str(json[comm_consts.KEY_ACTOR_REFID]))

            # ignore plugin ID at the start of the ref ID as this can vary by load order
            if ref_id.startswith('FE'):             #Item from lite mod, statically placed in CK, has 'FEXXX' prefix. 
                ref_id = ref_id[-3:].rjust(6,"0")   #Mask off prefix, pad w/'0'
            else:
                ref_id = ref_id[-6:]
            if base_id.startswith('FE'):
                base_id = base_id[-3:].rjust(6,"0")
            else:
                base_id = base_id[-6:]

            character_name: str = str(json[comm_consts.KEY_ACTOR_NAME])
            # An NPC that gave themselves a name (see TellName) is known by it, whatever the game currently shows. Their background
            # is still looked up under the game's name for them (eg "Fisherman")
            given_name: str | None = None
            lookup_name: str = character_name
            if self.__talk and not bool(json[comm_consts.KEY_ACTOR_ISPLAYER]):
                given_name = NpcRecords(conversation_log.game_path, self.__talk.context.world_id).get_given_name(ref_id)
                raw_custom_values = json.get(comm_consts.KEY_ACTOR_CUSTOMVALUES) or {}
                base_name = raw_custom_values.get(comm_consts.KEY_ACTOR_BASENAME) if isinstance(raw_custom_values, dict) else None
                if isinstance(base_name, str) and base_name.strip():
                    lookup_name = base_name.strip()
            gender: int = int(json[comm_consts.KEY_ACTOR_GENDER])
            race: str = str(json[comm_consts.KEY_ACTOR_RACE])
            actor_voice_model: str = str(json[comm_consts.KEY_ACTOR_VOICETYPE])
            parts = actor_voice_model.split('<')
            ingame_voice_model: str = parts[1].split(' ')[0] if len(parts) > 1 else actor_voice_model
            is_in_combat: bool = bool(json[comm_consts.KEY_ACTOR_ISINCOMBAT])
            is_enemy: bool = bool(json[comm_consts.KEY_ACTOR_ISENEMY])
            relationship_rank: int = int(json[comm_consts.KEY_ACTOR_RELATIONSHIPRANK])
            custom_values: dict[str, Any] = {}
            if json.__contains__(comm_consts.KEY_ACTOR_CUSTOMVALUES):
                custom_values = json[comm_consts.KEY_ACTOR_CUSTOMVALUES]
                if not custom_values:
                    custom_values: dict[str, Any] = {}
            equipment = Equipment({})
            if json.__contains__(comm_consts.KEY_ACTOR_EQUIPMENT):
                equipment = Equipment(self.__convert_to_equipment_item_dictionary(json[comm_consts.KEY_ACTOR_EQUIPMENT]))
            is_generic_npc: bool = False
            bio: str = ""
            tts_voice_model: str = ""
            csv_in_game_voice_model: str = ""
            advanced_voice_model: str = ""
            voice_accent: str = ""
            llm_service: str = ""
            llm_model: str = ""
            tts_service: str = ""
            is_player_character: bool = bool(json[comm_consts.KEY_ACTOR_ISPLAYER])
            if self.__talk and self.__talk.contains_character(ref_id):
                already_loaded_character: Character | None = self.__talk.get_character(ref_id)
                if already_loaded_character:
                    bio = already_loaded_character.bio
                    tts_voice_model = already_loaded_character.tts_voice_model
                    csv_in_game_voice_model = already_loaded_character.csv_in_game_voice_model
                    advanced_voice_model = already_loaded_character.advanced_voice_model
                    voice_accent = already_loaded_character.voice_accent
                    llm_service = already_loaded_character.llm_service
                    llm_model = already_loaded_character.llm_model
                    tts_service = already_loaded_character.tts_service
                    is_generic_npc = already_loaded_character.is_generic_npc
            elif self.__talk and not is_player_character :#If this is not the player and the character has not already been loaded
                external_info: external_character_info = self.__game.load_external_character_info(base_id, lookup_name, race, gender, actor_voice_model)
                
                bio = external_info.bio
                tts_voice_model = external_info.tts_voice_model
                csv_in_game_voice_model = external_info.csv_in_game_voice_model
                advanced_voice_model = external_info.advanced_voice_model
                voice_accent = external_info.voice_accent
                llm_service = external_info.llm_service
                llm_model = external_info.llm_model
                tts_service = external_info.tts_service
                is_generic_npc = external_info.is_generic_npc
                if is_generic_npc:
                    character_name = external_info.name
                    ingame_voice_model = external_info.ingame_voice_model
            elif self.__talk and is_player_character and self.__config.voice_player_input:
                if custom_values.__contains__(comm_consts.KEY_ACTOR_PC_VOICEMODEL):
                    tts_voice_model = self.__get_player_voice_model(str(custom_values[comm_consts.KEY_ACTOR_PC_VOICEMODEL]))
                else:
                    tts_voice_model = self.__get_player_voice_model(None)

            if given_name:
                if given_name != character_name:
                    custom_values[comm_consts.KEY_ACTOR_GAME_NAME] = character_name
                else:
                    self.__names_restored_in_game.pop(ref_id, None)
                # they have a name of their own now, and are not told to come up with one
                custom_values[comm_consts.KEY_ACTOR_ISUNIQUE] = True
                character_name = given_name
            return Character(base_id,
                            ref_id,
                            character_name,
                            gender,
                            race,
                            is_player_character,
                            bio,
                            is_in_combat,
                            is_enemy,
                            relationship_rank,
                            is_generic_npc,
                            ingame_voice_model,
                            tts_voice_model,
                            csv_in_game_voice_model,
                            advanced_voice_model,
                            voice_accent,
                            equipment,
                            custom_values,
                            llm_service=llm_service,
                            llm_model=llm_model,
                            tts_service=tts_service)
        except CharacterDoesNotExist:                 
            logger.error('Character not loaded. Restarting...')
            return None 
        except Exception as e:
            logger.error(f'Error loading character: {e}')
            return None
        
    def error_message(self, message: str) -> dict[str, Any]:
        return {
                comm_consts.KEY_REPLYTYPE: "error",
                "mantella_message": message
            }
    
    @utils.time_it
    def __get_player_voice_model(self, game_value: str | None) -> str:
        if game_value == None:
            return self.__config.player_voice_model
        return game_value
    
    @utils.time_it
    def __convert_to_equipment_item_dictionary(self, input_dict: dict[str, Any]) -> dict[str, EquipmentItem]:
        result: dict[str, EquipmentItem] = {}
        if input_dict:
            for slot, itemname in input_dict.items():
                result[slot] = EquipmentItem(itemname)
        return result

    @utils.time_it
    def __try_preload_voice_model(self):
        '''
        If the conversation has the following conditions:

        1. Single NPC (ie only one possible voice model to load)
        2. The player is not the first to speak (ie there is no player voice model)
        3. The conversation does not have a narrator (ie their is no narrator voice model)

        Then pre-load the NPC's voice model
        '''
        is_npc_speaking_first: bool = self.__automatic_greeting

        if not self.__talk.context.npcs_in_conversation.contains_multiple_npcs() and is_npc_speaking_first and not self.__conv_has_narrator:
            character_to_talk = self.__talk.context.npcs_in_conversation.last_added_character
            if character_to_talk:
                self.__talk.output_manager.tts.change_voice(
                    character_to_talk.tts_voice_model, 
                    character_to_talk.in_game_voice_model, 
                    character_to_talk.csv_in_game_voice_model, 
                    character_to_talk.advanced_voice_model, 
                    character_to_talk.voice_accent, 
                    voice_gender=character_to_talk.gender_raw,
                    voice_race=character_to_talk.race_raw
                )
            else:
                return self.error_message("Could not load initial character to talk to. Please try again.")
