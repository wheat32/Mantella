import re
from enum import Enum
from threading import Thread, Lock
import time
from typing import Any
from src.llm.ai_client import AIClient
from src.llm.sentence_content import SentenceTypeEnum, SentenceContent
from src.characters_manager import Characters
from src.conversation.conversation_log import conversation_log
from src.conversation.npc_records import NpcRecords
from src.conversation.action import Action
from src.llm.sentence_queue import SentenceQueue
from src.llm.sentence import Sentence
from src.remember.remembering import Remembering
from src.output_manager import ChatManager
from src.llm.output.actions_parser import actions_parser
from src.llm.messages import AssistantMessage, SystemMessage, UserMessage
from src.conversation.context import Context
from src.llm.message_thread import message_thread
from src.conversation.conversation_type import conversation_type, multi_npc, pc_to_npc, radiant
from src.character_manager import Character
from src.http.communication_constants import communication_constants as comm_consts
from src.stt.stt import Transcriber
import src.utils as utils
from src.actions.function_manager import FunctionManager

logger = utils.get_logger()


class conversation_continue_type(Enum):
    NPC_TALK = 1
    PLAYER_TALK = 2
    END_CONVERSATION = 3

class Conversation:
    TOKEN_LIMIT_PERCENT: float = 0.9
    TOKEN_LIMIT_RELOAD_MESSAGES: float = 0.1
    """Controls the flow of a conversation."""
    def __init__(self, context_for_conversation: Context, output_manager: ChatManager, rememberer: Remembering, llm_client: AIClient, stt: Transcriber | None, mic_input: bool, mic_ptt: bool, game = None) -> None:
        
        self.__context: Context = context_for_conversation
        self.__game = game
        self.__mic_input: bool = mic_input
        self.__mic_ptt: bool = mic_ptt
        self.__allow_interruption: bool = context_for_conversation.config.allow_interruption # allow mic interruption
        self.__player_speaks_first: bool = False # free-flow conversations: the NPC waits for what the player says instead of greeting them
        self.__is_player_interrupting = False
        self.__interrupted_npc_name: str | None = None
        self.__interruption_kind: str | None = None # see __interrupt_response
        self.__last_sentence_voice_duration: float = 0 # length of the voiceline last handed to the game (without the wait time buffer)
        self.__last_npc_speaker_name: str | None = None
        self.__stt: Transcriber | None = stt
        self.__events_refresh_time: float = context_for_conversation.config.events_refresh_time  # Time in seconds before events are considered stale
        self.__transcribed_text: str | None = None
        
        # Silence auto-response settings
        self.__silence_auto_response_enabled: bool = context_for_conversation.config.silence_auto_response_enabled
        self.__silence_auto_response_timeout: float = context_for_conversation.config.silence_auto_response_timeout
        self.__silence_auto_response_message: str = context_for_conversation.config.silence_auto_response_message
        self.__silence_auto_response_max_count: int = context_for_conversation.config.silence_auto_response_max_count
        self.__silence_auto_response_count: int = 0  # Track consecutive silent responses
        
        if not self.__context.npcs_in_conversation.contains_player_character(): # TODO: fix this being set to a radiant conversation because of NPCs in conversation not yet being added
            self.__conversation_type: conversation_type = radiant(context_for_conversation.config)
        else:
            self.__conversation_type: conversation_type = pc_to_npc(context_for_conversation.config)        
        self.__messages: message_thread = message_thread(self.__context.config, None)
        self.__output_manager: ChatManager = output_manager
        self.__rememberer: Remembering = rememberer
        self.__llm_client = llm_client
        self.__has_already_ended: bool = False
        self.__npc_spoke_in_response: bool = False # whether an NPC has said anything since the player last spoke
        self.__allow_mic_input: bool = True # this flag ensures mic input is disabled on conversation end
        self.__sentences: SentenceQueue = SentenceQueue()
        self.__generation_thread: Thread | None = None
        self.__generation_start_lock: Lock = Lock()
        
        # Set up Listen action callback to apply extended pause to STT
        if stt:
            self.__output_manager.set_on_listen_requested(lambda pause_secs: stt.set_temporary_pause(pause_secs))
        
        # self.__actions: list[Action] = actions
        self.last_sentence_audio_length = 0
        self.last_sentence_start_time = time.time()
        self.__end_conversation_keywords = utils.parse_keywords(context_for_conversation.config.end_conversation_keyword)
        self.__awaiting_action_result: bool = False

    @property
    def has_already_ended(self) -> bool:
        return self.__has_already_ended
    
    @property
    def context(self) -> Context:
        return self.__context
    
    @property
    def output_manager(self) -> ChatManager:
        return self.__output_manager
    
    @property
    def transcribed_text(self) -> str | None:
        return self.__transcribed_text
    
    @property
    def stt(self) -> Transcriber | None:
        return self.__stt
    
    @utils.time_it
    def add_or_update_character(self, new_character: list[Character]):
        """Adds or updates a character in the conversation.

        Args:
            new_character (Character): the character to add or update
        """
        characters_removed_by_update = self.__context.add_or_update_characters(new_character, len(self.__messages))
        if len(characters_removed_by_update) > 0:
            self.__save_conversation(is_reload=True, departed_npcs=characters_removed_by_update)

    @utils.time_it
    def start_conversation(self, player_speaks_first: bool = False) -> tuple[str, Sentence | None]:
        """Starts a new conversation.

        Args:
            player_speaks_first (bool): If True, the NPC does not open with a greeting, as the player is already talking to them (free-flow conversations)

        Returns:
            tuple[str, sentence | None]: Returns a tuple consisting of a reply type and an optional sentence
        """
        self.__player_speaks_first = player_speaks_first
        greeting: UserMessage | None = None if player_speaks_first else self.__conversation_type.get_user_message(self.__context, self.__messages)
        if greeting:
            greeting = self.update_game_events(greeting)
            self.__messages.add_message(greeting)
            self.__start_generating_npc_sentences()
            return comm_consts.KEY_REPLYTYPE_NPCTALK, None
        else:
            return comm_consts.KEY_REPLYTYPE_PLAYERTALK, None

    @utils.time_it
    def continue_conversation(self) -> tuple[str, Sentence | None]:
        """Main workhorse of the conversation. Decides what happens next based on the state of the conversation

        Returns:
            tuple[str, sentence | None]: Returns a tuple consisting of a reply type and an optional sentence
        """
        if self.has_already_ended:
            return comm_consts.KEY_REPLYTYPE_ENDCONVERSATION, None        
        if self.__llm_client.is_too_long(self.__messages, self.TOKEN_LIMIT_PERCENT):
            # Check if conversation too long and if yes initiate intermittent reload
            self.__initiate_reload_conversation()

        # interrupt response if player has spoken
        if self.__interruption_enabled() and self.__stt.has_player_spoken:
            return self.__interrupt_response(had_more_to_say=True)
        
        # restart mic listening as soon as NPC's first sentence is processed
        if self.__interruption_enabled() and not self.__stt.is_listening:
            mic_prompt = self.__get_mic_prompt()
            self.__stt.start_listening(mic_prompt, self.__get_npc_names())
        
        #Grab the next sentence from the queue
        next_sentence: Sentence | None = self.retrieve_sentence_from_queue()
        
        # Check if this is an action-only sentence (no text, but has actions)
        if next_sentence and len(next_sentence.text.strip()) == 0 and len(next_sentence.actions) > 0:
            ends_conversation = {'identifier': comm_consts.ACTION_ENDCONVERSATION} in next_sentence.actions
            if ends_conversation or any(action.get('identifier') in actions_parser.AFTER_SPEECH_ACTIONS for action in next_sentence.actions if isinstance(action, dict)):
                # eg opening the NPC's inventory: only once their last line has been played, unless the player speaks first
                while time.time() - self.last_sentence_start_time < self.last_sentence_audio_length:
                    if self.__interruption_enabled() and self.__stt.has_player_spoken:
                        return self.__interrupt_response(had_more_to_say=False)
                    time.sleep(0.01)
            if FunctionManager.any_action_requires_response(next_sentence.actions):
                self.__awaiting_action_result = True
            self.__apply_action_effects(next_sentence)
            return comm_consts.KEY_REPLYTYPE_NPCACTION, next_sentence
        elif next_sentence and len(next_sentence.text) > 0:
            if {'identifier': comm_consts.ACTION_REMOVECHARACTER} in next_sentence.actions:
                departing_npc = next_sentence.speaker
                self.__context.remove_character(departing_npc, len(self.__messages))
                self.__save_conversation(is_reload=True, departed_npcs=[departing_npc])
            #if there is a next sentence and it actually has content, return it as something for an NPC to say
            if self.last_sentence_audio_length > 0:
                logger.debug(f'Waiting {round(self.last_sentence_audio_length, 1)} seconds for last voiceline to play')
            # before immediately sending the next voiceline, give the player the chance to interrupt
            while time.time() - self.last_sentence_start_time < self.last_sentence_audio_length:
                if self.__interruption_enabled() and self.__stt.has_player_spoken:
                    # This sentence was already recorded as said, but is never played: the NPC did not say it
                    self.__unrecord_sentence(next_sentence)
                    return self.__interrupt_response(had_more_to_say=True)
                time.sleep(0.01)
            self.last_sentence_audio_length = next_sentence.voice_line_duration + self.__context.config.wait_time_buffer
            self.__last_sentence_voice_duration = next_sentence.voice_line_duration
            self.last_sentence_start_time = time.time()
            self.__apply_action_effects(next_sentence)
            self.__npc_spoke_in_response = True
            return comm_consts.KEY_REPLYTYPE_NPCTALK, next_sentence
        else:
            # Check if end conversation was requested via tool call
            if self.__output_manager.end_conversation_requested:
                self.__output_manager.clear_end_conversation_requested()
                # An NPC that ends the conversation after speaking has said its farewell in its own words already
                self.initiate_end_sequence(say_goodbye=not self.__npc_spoke_in_response)
                return comm_consts.KEY_REPLYTYPE_NPCTALK, None
            #Ask the conversation type here, if we should end the conversation
            if self.__conversation_type.should_end(self.__context, self.__messages):
                self.initiate_end_sequence()
                return comm_consts.KEY_REPLYTYPE_NPCTALK, None
            else:
                # If not ended, ask the conversation type for an automatic user message. If there is None, signal the game that the player must provide it
                # In a conversation the player started by speaking, nothing has been said yet at this point: the automatic greeting
                # is left out, so that the NPC listens to the player first
                awaiting_first_player_input = self.__player_speaks_first and len(self.__messages) == 1
                new_user_message = None if awaiting_first_player_input else self.__conversation_type.get_user_message(self.__context, self.__messages)
                if new_user_message:
                    new_user_message = self.update_game_events(new_user_message)
                    self.__messages.add_message(new_user_message)
                    self.__start_generating_npc_sentences()
                    return comm_consts.KEY_REPLYTYPE_NPCTALK, None
                else:
                    # The game enters the player input state as soon as player_talk is sent, after which no request
                    # is pending that could signal a voiceline cut. Hold the reply until the final voiceline finishes
                    # so a mic interruption during it can still cut the line in-game
                    if self.__interruption_enabled():
                        while time.time() - self.last_sentence_start_time < self.last_sentence_audio_length:
                            if self.__stt.has_player_spoken:
                                return self.__interrupt_response(had_more_to_say=False)
                            time.sleep(0.01)
                    return comm_consts.KEY_REPLYTYPE_PLAYERTALK, None

    def __apply_action_effects(self, sentence: Sentence) -> None:
        """Some actions also change what Mantella knows about NPCs: a name an NPC gave themselves (TellName), or that an NPC
        travels with the player (Follow / Unfollow). PermitTaking is limited to items that do belong to the NPC"""
        if not sentence or not sentence.actions:
            return
        try:
            records = NpcRecords(conversation_log.game_path, self.__context.world_id)
            refused_actions: list[dict] = []
            for action in list(sentence.actions):
                if not isinstance(action, dict):
                    continue
                identifier = action.get('identifier')
                arguments = action.get('arguments') if isinstance(action.get('arguments'), dict) else {}
                npcs = self.__get_action_npcs(arguments, sentence.speaker)
                if identifier == comm_consts.ACTION_NPC_TELLNAME:
                    for npc in npcs[:1]:
                        if not self.__rename_npc(records, npc, NpcRecords.clean_name(arguments.get('name'))):
                            refused_actions.append(action)
                elif identifier == comm_consts.ACTION_NPC_FOLLOW:
                    for npc in npcs:
                        records.set_companion(npc.ref_id, str(arguments.get('purpose') or '').strip(), str(arguments.get('destination') or '').strip())
                elif identifier == comm_consts.ACTION_NPC_UNFOLLOW:
                    for npc in npcs:
                        records.remove_companion(npc.ref_id)
                elif identifier == comm_consts.ACTION_NPC_PERMITTAKING and npcs:
                    owned = npcs[0].get_custom_character_value(comm_consts.KEY_ACTOR_OWNEDITEMS)
                    arguments['items'] = self.match_owned_items(arguments.get('items'), owned if isinstance(owned, list) else [])
                    amount = self.get_permitted_amount(arguments.get('amount'))
                    if amount > 0:
                        arguments['amount'] = amount
                    else:
                        arguments.pop('amount', None) # all of it
                    action['arguments'] = arguments
            for action in refused_actions:
                sentence.actions.remove(action) # the game is not asked to carry it out
        except Exception as e:
            logger.warning(f'Could not apply the effects of an action: {e}')

    def __get_action_npcs(self, arguments: dict, speaker: Character | None) -> list[Character]:
        """The NPCs an action is for: those named in its arguments, else the one who spoke"""
        names = arguments.get('source')
        names = names if isinstance(names, list) else [names] if isinstance(names, str) else []
        npcs: list[Character] = []
        for name in names:
            try:
                npc = self.__context.npcs_in_conversation.get_character_by_name(str(name))
            except KeyError:
                continue
            if npc and not npc.is_player_character:
                npcs.append(npc)
        if not npcs and speaker and not speaker.is_player_character:
            npcs.append(speaker)
        return npcs

    def __rename_npc(self, records: NpcRecords, npc: Character, new_name: str) -> bool:
        """An NPC without a name of their own told the player their name: from now on they are known by it, also to their memories.

        Returns:
            bool: False if the name is refused because someone else already goes by it. The game is then not told about it either"""
        if not new_name or new_name == npc.name or npc.get_custom_character_value(comm_consts.KEY_ACTOR_ISUNIQUE) is True:
            return True
        old_name = npc.name
        clash = NpcRecords.find_name_clash(new_name, self.__get_taken_names(records, npc))
        if clash:
            self.__context.add_ingame_event(f"{old_name} cannot go by the name {new_name}: someone else is already called {clash}. "
                                            f"{old_name} has a different name, which they give the next time they are asked.")
            logger.log(23, f"{old_name} is not renamed to '{new_name}': someone else is already called {clash}")
            return False
        records.set_given_name(npc.ref_id, new_name)
        # everyone who hears the name knows it from now on, also when they see its bearer from afar another day
        records.add_known_names([character.ref_id for character in self.__context.npcs_in_conversation.get_all_characters() if character is not npc and not character.is_player_character], [new_name])
        records.move_memories(npc.ref_id, old_name, new_name)
        if self.__context.npcs_in_conversation.rename_character(old_name, new_name):
            self.__context.add_ingame_event(f"From now on, {old_name} is called {new_name}.")
            logger.log(23, f'{old_name} is called {new_name} from now on')
        return True

    def __get_taken_names(self, records: NpcRecords, npc: Character) -> list[str]:
        """Names an NPC cannot give themselves: those other NPCs gave themselves, those of everyone else in the conversation,
        and those of the characters Mantella knows of in the game"""
        taken_names = records.get_given_names(except_ref_id=npc.ref_id)
        taken_names += [character.name for character in self.__context.npcs_in_conversation.get_all_characters() if character is not npc]
        try:
            taken_names += [str(name) for name in self.__game.character_df['name'].dropna().tolist()]
        except Exception: # no game or character list to check against (eg in tests)
            pass
        return taken_names

    @staticmethod
    def is_response_owed(last_message: Any) -> bool:
        """Whether the conversation stands at something that was said to the NPCs and that none of them has answered yet"""
        return isinstance(last_message, UserMessage)

    @staticmethod
    def get_permitted_amount(amount: Any) -> int:
        """How many of each belonging an NPC lets the player take, as the LLM gave it. 0 for no limit"""
        try:
            return max(int(amount), 0) if not isinstance(amount, bool) else 0
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def match_owned_items(requested: Any, owned: list[str]) -> list[str]:
        """The names of the NPC's belongings that the LLM meant (it may leave out or change a word): eg "salmon" -> "Salmon Meat".
        Only belongings that are listed for the NPC count"""
        requested_names = requested if isinstance(requested, list) else [requested] if isinstance(requested, str) else []
        owned_names = [re.sub(r'\s*\(\d+\)$', '', str(item)).strip() for item in owned if str(item).strip()]
        matched: list[str] = []
        for wanted in requested_names:
            wanted_text = re.sub(r'\s*\(\d+\)$', '', str(wanted)).strip().lower()
            if not wanted_text:
                continue
            for name in owned_names:
                lower = name.lower()
                if (lower == wanted_text or wanted_text in lower or lower in wanted_text) and name not in matched:
                    matched.append(name)
        return matched

    def __interruption_enabled(self) -> bool:
        """Whether the player can interrupt NPC voicelines by speaking over them (mic input with interruptions enabled)"""
        return (self.__stt is not None
                and self.__mic_input
                and self.__allow_interruption
                # With push-to-talk, pressing the key while an NPC speaks interrupts them. This needs Mantella itself to watch the key
                # (`Push-to-Talk` in the game's mod menu): if only the game knows about the key, speech cannot be told apart from background noise
                and (not self.__mic_ptt or self.__stt.ptt_enabled)
                and self.__allow_mic_input
                and not isinstance(self.__conversation_type, radiant))

    # Speech that starts this close to the end of the NPC's line (or later) does not cut the line off: voicelines often end in
    # a short silence, and answering as the NPC finishes is not talking over them
    LINE_END_GRACE_SECONDS: float = 1.0

    def __interrupt_response(self, had_more_to_say: bool) -> tuple[str, None]:
        """Stops the current response so the game can request the player's input

        The playing voiceline keeps playing while the player speaks over it
        and is only cut once the new response starts (game-side via _playerInputPending, Python-side in
        process_player_input), keeping the silence gap between the old and new voiceline short

        Args:
            had_more_to_say (bool): whether the NPC had more lines to say (or was still generating them) after the current one
        """
        self.__stop_generation()
        self.__sentences.clear()
        self.__is_player_interrupting = True
        self.__interruption_kind = self.get_interruption_kind(self.__stt.speech_start_time if self.__stt else None, time.time(),
                                                              self.last_sentence_start_time, self.__last_sentence_voice_duration,
                                                              had_more_to_say, self.LINE_END_GRACE_SECONDS)
        self.__interrupted_npc_name = self.__last_npc_speaker_name
        if self.__stt is not None and self.__stt.ptt_enabled:
            # Pressing the push-to-talk key is a deliberate interruption (unlike noise picked up by an open mic),
            # so audio played by Mantella itself is stopped right away
            self.__output_manager.stop_external_playback()
        # the interrupted line's estimated duration no longer applies
        self.last_sentence_audio_length = 0
        self.__last_sentence_voice_duration = 0
        return comm_consts.KEY_REQUESTTYPE_TTS, None

    @staticmethod
    def get_interruption_kind(speech_start_time: float | None, now: float, line_start_time: float, line_duration: float,
                              had_more_to_say: bool, grace_seconds: float) -> str | None:
        """How the player's speech relates to what the NPC was saying

        Returns:
            str | None: 'mid_line' if the player talked over the line being spoken, 'between_lines' if the line was (as good as)
            finished but the NPC had more to say, None if the NPC had finished anyway
        """
        started = speech_start_time if speech_start_time is not None and speech_start_time <= now else now
        line_end = line_start_time + line_duration
        if line_duration > 0 and line_end - started > grace_seconds:
            return 'mid_line'
        if had_more_to_say:
            return 'between_lines'
        return None

    def __unrecord_sentence(self, sentence: Sentence) -> None:
        """Takes back a sentence that was recorded as said but never handed to the game"""
        last_message = self.__messages.get_last_assistant_message()
        if last_message and last_message.remove_sentence(sentence) and last_message.sentence_count == 0 and not last_message.tool_calls:
            self.__messages.remove_message(last_message)

    @utils.time_it
    def process_player_input(self, player_text: str) -> tuple[str, bool, Sentence|None]:
        """Submit the input of the player to the conversation

        Args:
            player_text (str): The input text / voice transcribe of what the player character is supposed to say. Can be empty if mic input has not yet been parsed

        Returns:
            tuple[str, bool]: Returns a tuple consisting of updated player text (if using mic input) and whether or not in-game events need to be refreshed (depending on how much time has passed)
        """
        player_character = self.__context.npcs_in_conversation.get_player_character()
        if not player_character:
            return '', False, None # If there is no player in the conversation, exit here
        
        events_need_updating: bool = False
        self.__npc_spoke_in_response = False

        with self.__generation_start_lock: #This lock makes sure no new generation by the LLM is started while we clear this
            self.__stop_generation() # Stop generation of additional sentences right now
            self.__sentences.clear() # Clear any remaining sentences from the list

            # If the player's input does not already exist, parse mic input if mic is enabled
            if self.__mic_input and len(player_text) == 0:
                player_text = None
                
                listen_mode_active = self.__output_manager.listen_requested
                if listen_mode_active:
                    self.__output_manager.clear_listen_requested()
                
                if not self.__stt.is_listening and self.__allow_mic_input:
                    self.__stt.start_listening(self.__get_mic_prompt(), self.__get_npc_names())
                
                # Use timeout if timeout is enabled, max count is not reached, and Listen mode is not active
                use_silence_timeout = (self.__silence_auto_response_enabled and 
                                       self.__silence_auto_response_count < self.__silence_auto_response_max_count and
                                       not listen_mode_active)
                silence_timeout = self.__silence_auto_response_timeout if use_silence_timeout else 0
                
                # Start tracking how long it has taken to receive a player response
                input_wait_start_time = time.time()
                while not player_text:
                    player_text = self.__stt.get_latest_transcription(silence_timeout=silence_timeout)
                    
                    # Handle silence timeout (None returned)
                    if player_text is None:
                        self.__silence_auto_response_count += 1
                        logger.log(23, f"Player silent for {self.__silence_auto_response_timeout} seconds. Auto-response count: {self.__silence_auto_response_count}/{self.__silence_auto_response_max_count}")
                        player_text = self.__silence_auto_response_message
                        
                        # If max count reached, log that auto-response is now disabled
                        if self.__silence_auto_response_count >= self.__silence_auto_response_max_count:
                            logger.log(23, f"Max consecutive silence count ({self.__silence_auto_response_max_count}) reached. Auto-response disabled until player speaks")
                        break
                    elif player_text:
                        # Player spoke -> reset the silence counter
                        self.__silence_auto_response_count = 0
                    
                if time.time() - input_wait_start_time >= self.__events_refresh_time:
                    # If too much time has passed, in-game events need to be updated
                    events_need_updating = True
                    logger.debug('Updating game events...')
                    return player_text, events_need_updating, None
                
                # Stop listening once input has been detected to give the NPC a chance to speak
                # This also needs to apply when interruptions are allowed, 
                # otherwise the player could constantly speak over the NPC and never hear a response
                self.__stt.stop_listening()

            # The player's input is now confirmed and the new response is about to start, 
            # so stop any Python-side streamed playback still playing.
            self.__output_manager.stop_external_playback()

            new_message: UserMessage = UserMessage(self.__context.config, player_text, player_character.name, False)
            new_message.is_multi_npc_message = self.__context.npcs_in_conversation.contains_multiple_npcs()
            new_message = self.update_game_events(new_message)
            self.__messages.add_message(new_message)
            player_voiceline = self.__get_player_voiceline(player_character, player_text)
            text = new_message.text
            logger.log(23, f"Text passed to NPC: {text}")

        ejected_npc = self.__does_dismiss_npc_from_conversation(text)
        if ejected_npc:
            self.__prepare_eject_npc_from_conversation(ejected_npc)
        elif self.__has_conversation_ended(text):
            new_message.is_system_generated_message = True # Flag message containing goodbye as a system message to exclude from summary
            self.initiate_end_sequence()
        else:
            self.__start_generating_npc_sentences()

        return player_text, events_need_updating, player_voiceline

    def __get_mic_prompt(self):
        mic_prompt = f"This is a conversation with {self.__context.get_character_names_as_text(False)} in {self.__context.location}."
        #logger.log(23, f'Context for mic transcription: {mic_prompt}')
        return mic_prompt

    def __get_npc_names(self) -> list[str]:
        """The names of the NPCs in the conversation, used to correct names misheard by the speech-to-text model"""
        return [npc.name for npc in self.__context.npcs_in_conversation.get_non_player_characters()]
    
    @utils.time_it
    def __get_player_voiceline(self, player_character: Character | None, player_text: str) -> Sentence | None:
        """Synthesizes the player's input if player voice input is enabled, or else returns None
        """
        player_character_voiced_sentence: Sentence | None = None
        if self.__should_voice_player_input(player_character):
            player_character_voiced_sentence = self.__output_manager.generate_sentence(SentenceContent(player_character, player_text, SentenceTypeEnum.SPEECH, False))
            if player_character_voiced_sentence.error_message:
                player_message_content: SentenceContent = SentenceContent(player_character, player_text, SentenceTypeEnum.SPEECH, False)
                player_character_voiced_sentence = Sentence(player_message_content, "" , 2.0)

        return player_character_voiced_sentence

    @utils.time_it
    def update_context(self, location: str | None, time: int, custom_ingame_events: list[str] | None, weather: str | None, npcs_nearby: list[dict[str, Any]] | None, custom_context_values: dict[str, Any] | None, config_settings: dict[str, Any] | None, game_days: float | None = None):
        """Updates the context with a new set of values

        Args:
            location (str): the location the characters are currently in
            time (int): the current ingame time
            custom_ingame_events (list[str]): a list of events that happend since the last update
            custom_context_values (dict[str, Any]): the current set of context values
            game_days (float): the full game timestamp (days.fraction)
        """
        self.__context.update_context(location, time, custom_ingame_events, weather, npcs_nearby, custom_context_values, config_settings, game_days)
        if self.__context.have_actors_changed:
            self.__update_conversation_type()
            self.__context.have_actors_changed = False

    @utils.time_it
    def __update_conversation_type(self):
        """This changes between pc_to_npc, multi_npc and radiant conversation_types based on the current state of the context
        """
        # If the conversation can proceed for the first time, it starts and we add the system_message with the prompt
        if not self.__has_already_ended:
            # Someone joining or leaving restarts the prompt. A response that was being written at that moment is thrown away
            was_responding = self.__generation_thread is not None and self.__generation_thread.is_alive()
            self.__stop_generation()
            self.__sentences.clear()
            
            if not self.__context.npcs_in_conversation.contains_player_character():
                self.__conversation_type = radiant(self.__context.config)
            elif self.__context.npcs_in_conversation.active_character_count() >= 3:
                self.__conversation_type = multi_npc(self.__context.config)
            else:
                self.__conversation_type = pc_to_npc(self.__context.config)

            new_prompt = self.__conversation_type.generate_prompt(self.__context)        
            if len(self.__messages) == 0:
                self.__messages: message_thread = message_thread(self.__context.config, new_prompt)
            else:
                self.__conversation_type.adjust_existing_message_thread(new_prompt, self.__messages)
                self.__messages.reload_message_thread(new_prompt, self.__llm_client.is_too_long, self.TOKEN_LIMIT_RELOAD_MESSAGES)
                if was_responding and self.is_response_owed(self.__messages.get_last_message()):
                    # What was said last has not been answered yet: the response is written again, with the new prompt
                    logger.log(23, 'The characters in the conversation changed while a response was being written. Writing it again...')
                    self.__start_generating_npc_sentences()

    @utils.time_it
    def update_game_events(self, message: UserMessage) -> UserMessage:
        """Add in-game events to player's response"""

        all_ingame_events = self.__context.get_context_ingame_events()
        if self.__output_manager.discarded_character_name:
            discarded = self.__output_manager.discarded_character_name
            npc_names = [c.name for c in self.__context.npcs_in_conversation.get_non_player_characters()]
            all_ingame_events.append(f"{discarded} is not in this conversation. Only {', '.join(npc_names)} can speak.")
            self.__output_manager.clear_discarded_character_name()
        if self.__is_player_interrupting:
            interruption_event = self.__get_interruption_event()
            if interruption_event:
                all_ingame_events.append(interruption_event)
            self.__is_player_interrupting = False
            self.__interrupted_npc_name = None
            self.__interruption_kind = None
        max_events = min(len(all_ingame_events) ,self.__context.config.max_count_events)
        message.add_event(all_ingame_events[-max_events:])
        self.__context.clear_context_ingame_events()        

        if message.count_ingame_events() > 0:            
            logger.log(28, f'In-game events since previous exchange:\n{message.get_ingame_events_text()}')

        return message

    def __get_interruption_event(self) -> str:
        """Tells the LLM that the player spoke before an NPC had finished, so that the NPC knows they did not get to say everything"""
        player = self.__context.npcs_in_conversation.get_player_character()
        return self.get_interruption_event_text(player.name if player else 'The player', self.__interrupted_npc_name, self.__interruption_kind)

    @staticmethod
    def get_interruption_event_text(player_name: str, npc_name: str | None, kind: str | None) -> str:
        if kind is None:
            return ''
        if not npc_name:
            return f"{player_name} spoke up before everything had been said."
        if kind == 'mid_line':
            return (f"{player_name} cut in while {npc_name} was still speaking, so {npc_name} did not get to finish their sentence. "
                    f"{npc_name} answers what {player_name} said. Whether {npc_name} remarks on being cut off depends on their personality "
                    f"and on how rude it was; most people let it go.")
        return f"{player_name} spoke up before {npc_name} had said everything they meant to, so {npc_name} left the rest unsaid."

    @utils.time_it
    def resume_after_interrupting_action(self) -> bool:
        """Inject a synthetic user message once action results arrive so the LLM can continue
        
        Returns:
            bool: True if conversation was resumed, False if no action was awaiting or no events available
        """
        if not self.__awaiting_action_result:
            return False

        pending_events = self.__context.get_context_ingame_events()
        if not pending_events:
            return False

        # Add synthetic user message containing just the new in-game events
        player_character = self.__context.npcs_in_conversation.get_player_character()
        player_name = player_character.name if player_character else ""
        synthetic_message = UserMessage(self.__context.config, "", player_name, True)
        synthetic_message.is_multi_npc_message = self.__context.npcs_in_conversation.contains_multiple_npcs()
        synthetic_message = self.update_game_events(synthetic_message)
        self.__messages.add_message(synthetic_message)

        self.__sentences.clear()
        self.__awaiting_action_result = False
        # Do not allow the LLM to use tools a second time in a row (can cause an endless loop)
        self.__start_generating_npc_sentences(allow_tool_use=False)
        
        return True

    @utils.time_it
    def retrieve_sentence_from_queue(self) -> Sentence | None:
        """Retrieves the next sentence from the queue.
        If there is a sentence, adds the sentence to the last assistant_message of the message_thread.
        If the last message is not an assistant_message, a new one will be added.

        Returns:
            sentence | None: The next sentence from the queue or None if the queue is empty
        """
        next_sentence: Sentence | None = self.__sentences.get_next_sentence() #This is a blocking call. Execution will wait here until queue is filled again
        if not next_sentence:
            return None
        
        if not next_sentence.is_system_generated_sentence and not next_sentence.speaker.is_player_character:
            last_message = self.__messages.get_last_message()
            if not isinstance(last_message, AssistantMessage):
                last_message = AssistantMessage(self.__context.config)
                last_message.is_multi_npc_message = self.__context.npcs_in_conversation.contains_multiple_npcs()
                self.__messages.add_message(last_message)
            last_message.add_sentence(next_sentence)
            if next_sentence.text.strip():
                self.__last_npc_speaker_name = next_sentence.speaker.name
        return next_sentence
   
    @staticmethod
    def with_end_punctuation(text: str) -> str:
        """A line set in the settings without punctuation at its end (eg "Safe travels") gets a period, so that its subtitle reads as a sentence"""
        text = text.strip()
        if text and text[-1].isalnum():
            return text + '.'
        return text

    @utils.time_it
    def initiate_end_sequence(self, say_goodbye: bool = True):
        """Replaces all remaining sentences with a "goodbye" sentence that also prompts the game to request a stop to the conversation using an action

        Args:
            say_goodbye: If False, the game is asked to stop the conversation without the NPC saying the goodbye line
        """
        if not self.__has_already_ended:
            config = self.__context.config            
            self.__stop_generation()
            self.__sentences.clear()
            if self.__stt:
                self.__stt.stop_listening()
                self.__allow_mic_input = False
            # say goodbyes
            npc = self.__context.npcs_in_conversation.last_added_character
            if npc and not say_goodbye:
                end_action = {'identifier': comm_consts.ACTION_ENDCONVERSATION}
                self.__sentences.put(Sentence(SentenceContent(npc, "", SentenceTypeEnum.SPEECH, True, [end_action]), "", 0))
            elif npc:
                goodbye_sentence = self.__output_manager.generate_sentence(SentenceContent(npc, self.with_end_punctuation(config.goodbye_npc_response), SentenceTypeEnum.SPEECH, True))
                if goodbye_sentence:
                    goodbye_sentence.actions.append({'identifier': comm_consts.ACTION_ENDCONVERSATION})
                    self.__sentences.put(goodbye_sentence)
                    
    @utils.time_it
    def contains_character(self, ref_id: str) -> bool:
        for actor in self.__context.npcs_in_conversation.get_all_characters():
            if actor.ref_id == ref_id:
                return True
        return False
    
    @utils.time_it
    def get_character(self, ref_id: str) -> Character | None:
        for actor in self.__context.npcs_in_conversation.get_all_characters():
            if actor.ref_id == ref_id:
                return actor
        return None

    def note_player_walked_away(self) -> None:
        """Records that the player left the conversation by walking away, so that it becomes part of the NPCs' memories"""
        player = self.__context.npcs_in_conversation.get_player_character()
        npc_names = [npc.name for npc in self.__context.npcs_in_conversation.get_non_player_characters()]
        if not player or not npc_names:
            return
        note = UserMessage(self.__context.config, "", player.name, False)
        note.is_multi_npc_message = self.__context.npcs_in_conversation.contains_multiple_npcs()
        note.add_event([self.get_walked_away_event_text(player.name, npc_names)])
        self.__messages.add_message(note)

    @staticmethod
    def get_walked_away_event_text(player_name: str, npc_names: list[str]) -> str:
        names = ', '.join(npc_names)
        return (f"{player_name} walked away from {names} in the middle of the conversation, without saying goodbye. How much "
                f"{names} minded depends on their personality and on who {player_name} is to them.")

    @utils.time_it
    def end(self, end_timestamp: float | None = None, remember: bool = True):
        """Ends a conversation
        
        Args:
            end_timestamp: Optional game timestamp (days passed as float) when conversation ends
            remember: If False, the conversation is not added to the NPCs' memories (eg because a save was loaded during it)
        """
        self.__has_already_ended = True
        self.__stop_generation()
        self.__sentences.clear()
        # Stop the mic so that nothing said after the conversation is picked up as input for the next one
        if self.__stt and self.__stt.is_listening:
            try:
                self.__stt.stop_listening()
            except Exception as e:
                logger.warning(f'Could not stop listening for mic input: {e}')
        if remember:
            self.__save_conversation(is_reload=False, end_timestamp=end_timestamp)
    
    @utils.time_it
    def __start_generating_npc_sentences(self, allow_tool_use: bool = True):
        """Starts a background Thread to generate sentences into the SentenceQueue"""    
        with self.__generation_start_lock:
            if not self.__generation_thread or not self.__generation_thread.is_alive():
                self.__sentences.is_more_to_come = True
                # Generate tools if advanced actions are enabled
                tools = None
                if self.context.config.advanced_actions_enabled and allow_tool_use:
                    tools = FunctionManager.generate_context_aware_tools(self.__context, self.__game)
                    self.__log_offered_tools(tools)
                def thread_target():
                    self.__output_manager.generate_response(self.__messages, self.__context.npcs_in_conversation, self.__sentences, self.context.config.actions, tools, self.__game)
                self.__generation_thread = Thread(target=thread_target)
                self.__generation_thread.start()

    def __log_offered_tools(self, tools: list[dict] | None) -> None:
        """Logs which actions the LLM can use right now, whenever that changes during a conversation"""
        names = sorted(str(tool.get('function', {}).get('name', '')) for tool in tools or [])
        if names != getattr(self, '_Conversation__logged_tool_names', None):
            self.__logged_tool_names = names
            logger.log(23, f"Actions the LLM can use now: {', '.join(names) or 'none'}")

    @utils.time_it
    def __stop_generation(self):
        """Stops the current generation of sentences if there is one
        """
        self.__output_manager.stop_generation()
        while self.__generation_thread and self.__generation_thread.is_alive():
            time.sleep(0.1)
        self.__generation_thread = None

    @utils.time_it
    def __prepare_eject_npc_from_conversation(self, npc: Character):
        if not self.__has_already_ended:            
            self.__stop_generation()
            self.__sentences.clear()            
            # say goodbye
            goodbye_sentence = self.__output_manager.generate_sentence(SentenceContent(npc, self.with_end_punctuation(self.__context.config.goodbye_npc_response), SentenceTypeEnum.SPEECH, False))
            if goodbye_sentence:
                goodbye_sentence.actions.append({'identifier':comm_consts.ACTION_REMOVECHARACTER})
                self.__sentences.put(goodbye_sentence)        

    @utils.time_it
    def __save_conversation(self, is_reload: bool, departed_npcs: list[Character] | None = None, end_timestamp: float | None = None):
        """Saves conversation log and state for each NPC in the conversation"""
        npcs = self.__context.npcs_in_conversation

        if departed_npcs is not None:
            npcs_to_summarize = departed_npcs
        else:
            npcs_to_summarize = npcs.get_non_player_characters()

        for npc in npcs_to_summarize:
            conversation_log.save_conversation_log(npc, self.__messages.transform_to_openai_messages(self.__messages.get_talk_only()), self.__context.world_id)
        
        # Skip summary generation if disabled (but always allow reloads to save state)
        if not is_reload and not self.__context.config.conversation_summary_enabled:
            logger.info("Conversation summaries disabled. Skipping summary generation.")
            # Even when skipping summaries, clear any pending shares to avoid leaking them
            npcs.clear_pending_shares()
            return

        # Get and clear pending shares (only on final save, not reload)
        pending_shares = None
        if not is_reload:
            pending_shares = npcs.get_pending_shares()
            npcs.clear_pending_shares()

        # Fall back to the latest game timestamp from context updates if no explicit timestamp was provided
        if end_timestamp is None:
            end_timestamp = self.__context.game_days

        is_radiant = isinstance(self.__conversation_type, radiant)
        self.__rememberer.save_conversation_state(self.__messages, npcs_to_summarize, npcs, self.__context.world_id, is_reload, pending_shares, end_timestamp, is_radiant)

    @utils.time_it
    def __initiate_reload_conversation(self):
        """Places a "gather thoughts" sentence add the front of the queue that also prompts the game to request a reload of the conversation using an action"""
        latest_npc = self.__context.npcs_in_conversation.last_added_character
        if not latest_npc: 
            self.initiate_end_sequence()
            return
        
        # Play gather thoughts
        collecting_thoughts_text = self.__context.config.collecting_thoughts_npc_response
        collecting_thoughts_sentence = self.__output_manager.generate_sentence(SentenceContent(latest_npc, collecting_thoughts_text, SentenceTypeEnum.SPEECH, True))
        if collecting_thoughts_sentence:
            collecting_thoughts_sentence.actions.append({'identifier': comm_consts.ACTION_RELOADCONVERSATION})
            self.__sentences.put_at_front(collecting_thoughts_sentence)
    
    @utils.time_it
    def reload_conversation(self):
        """Reloads the conversation
        """
        self.__save_conversation(is_reload=True)
        # Reload
        new_prompt = self.__conversation_type.generate_prompt(self.__context)
        self.__messages.reload_message_thread(new_prompt, self.__llm_client.is_too_long, self.TOKEN_LIMIT_RELOAD_MESSAGES)

    @utils.time_it
    def __has_conversation_ended(self, last_user_text: str) -> bool:
        """Checks if the last player text has ended the conversation

        Args:
            last_user_text (str): the text to check

        Returns:
            bool: true if the conversation has ended, false otherwise
        """
        # transcriber = self.__stt
        config = self.__context.config
        transcript_cleaned = utils.clean_text(last_user_text)

        # check if user is ending conversation
        return Transcriber.activation_name_exists(transcript_cleaned, self.__end_conversation_keywords)

    @utils.time_it
    def __does_dismiss_npc_from_conversation(self, last_user_text: str) -> Character | None:
        """Checks if the last player text dismisses an NPC from the conversation

        Args:
            last_user_text (str): the text to check

        Returns:
            bool: true if the conversation has ended, false otherwise
        """
        transcript_cleaned = utils.clean_text(last_user_text)

        words = transcript_cleaned.split()
        for i, word in enumerate(words):
            if word in self.__end_conversation_keywords:
                if i < (len(words) - 1):
                    next_word = words[i + 1]
                    for npc_name in self.__context.npcs_in_conversation.get_all_names():
                        if next_word in npc_name.lower().split():
                            return self.__context.npcs_in_conversation.get_character_by_name(npc_name)
        return None
    
    @utils.time_it
    def __should_voice_player_input(self, player_character: Character) -> bool:
        game_value: Any = player_character.get_custom_character_value(comm_consts.KEY_ACTOR_PC_VOICEPLAYERINPUT)
        if game_value == None:
            return self.__context.config.voice_player_input
        return game_value
