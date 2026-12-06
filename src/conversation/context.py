import re
from typing import Any, Hashable
from src.conversation.action import Action
from src.conversation.npc_records import NpcRecords
from src.http.communication_constants import communication_constants
from src.conversation.conversation_log import conversation_log
from src.characters_manager import Characters
from src.remember.remembering import Remembering
from src import utils
from src.utils import get_time_group
from src.character_manager import Character, get_genders_text, get_races_text, get_genders_and_races_text, knows_player_name
from src.config.config_loader import ConfigLoader
from src.llm.llm_client import LLMClient
from src.config.definitions.game_definitions import GameEnum

logger = utils.get_logger()


class Context:
    """Holds the context of a conversation
    """
    TOKEN_LIMIT_PERCENT: float = 0.45
    MAX_TAKEN_NAMES_LISTED: int = 40 # see get_taken_names_note

    @utils.time_it
    def __init__(self, world_id: str, config: ConfigLoader, client: LLMClient, rememberer: Remembering, language: dict[Hashable, str]) -> None:
        self.__world_id = world_id
        self.__hourly_time = config.hourly_time
        self.__prev_game_time: tuple[str | None, str] | None = None
        self.__npcs_in_conversation: Characters = Characters()
        self.__config: ConfigLoader = config
        self.__client: LLMClient = client
        self.__rememberer: Remembering = rememberer
        self.__language: dict[Hashable, str] = language
        self.__weather: str = ""
        self.__config_settings: dict[str, Any] = {}
        self.__custom_context_values: dict[str, Any] = {}
        self.__ingame_time: int = 12
        self.__game_days: float = 1.0  # Full game timestamp (days.fraction)
        self.__ingame_events: list[str] = []
        self.__vision_hints: str = ''
        self.__have_actors_changed: bool = False
        self.__game: GameEnum = config.game
        self.__prev_nearby_npc_names: list[str] = []  # Cache for nearby NPC names

        self.__prev_location: str | None = None
        if self.__game.base_game == GameEnum.FALLOUT4:
            self.__location: str = 'the Commonwealth'
        else:
            self.__location: str = "Skyrim"

    @property
    def world_id(self) -> str:
        return self.__world_id

    @property
    def npcs_in_conversation(self) -> Characters:
        return self.__npcs_in_conversation
    
    @property
    def config(self) -> ConfigLoader:
        return self.__config

    @property
    def prompt_multinpc(self) -> str:
        return self.__config.multi_npc_prompt
    
    @property
    def location(self) -> str:
        return self.__location
    
    @property
    def language(self) -> dict[Hashable, str]:
        return self.__language
    
    @location.setter
    def location(self, value: str):
        self.__location = value

    @property
    def ingame_time(self) -> int:
        return self.__ingame_time
    
    @ingame_time.setter
    def ingame_time(self, value: int):
        self.__ingame_time = value

    @property
    def game_days(self) -> float:
        return self.__game_days

    @property
    def have_actors_changed(self) -> bool:
        return self.__have_actors_changed
    
    @have_actors_changed.setter
    def have_actors_changed(self, value: bool):
        self.__have_actors_changed = value

    def get_config_setting(self, key: str) -> Any | None:
        if self.__config_settings.__contains__(key):
            return self.__config_settings[key]
        return None
    @property
    def vision_hints(self) -> dict[Hashable, str]:
        return self.__vision_hints
    
    @utils.time_it
    def set_vision_hints(self, names: str, distances: str):
        def get_category(distance):
            if distance < 150:
                return "very close"
            elif distance < 500:
                return "close"
            elif distance < 1000:
                return "medium distance"
            elif distance < 2500:
                return "far"
            else:
                return "very far"
        
        names = [x.strip('[]') for x in names.split(',')]
        distances = [float(x.strip('[]')) for x in distances.split(',')]

        pairs = sorted(zip(distances, names))
        descriptions = [f"{name} ({get_category(dist)})" for dist, name in pairs]
        self.__vision_hints = "Characters currently in view: " + ", ".join(descriptions)

    @utils.time_it
    def get_custom_context_value(self, key: str) -> Any | None:
        if self.__custom_context_values and self.__custom_context_values.__contains__(key):
            return self.__custom_context_values[key]
        return None

    @utils.time_it
    def get_context_ingame_events(self) -> list[str]:
        return self.__ingame_events
    
    @utils.time_it
    def clear_context_ingame_events(self):
        self.__ingame_events.clear()

    @utils.time_it
    def add_or_update_characters(self, new_list_of_npcs: list[Character], message_count: int) -> list[Character]:
        removed_npcs = []
        for npc in new_list_of_npcs:
            if not self.__npcs_in_conversation.contains_character(npc):
                self.__npcs_in_conversation.add_or_update_character(npc, message_count)
                #self.__ingame_events.append(f"{npc.name} has joined the conversation")
                self.__have_actors_changed = True
            else:
                #check for updates in the transient stats and generate update events
                self.__update_ingame_events_on_npc_change(npc)
                self.__npcs_in_conversation.add_or_update_character(npc, message_count)
        for npc in self.__npcs_in_conversation.get_all_characters():
            if not npc in new_list_of_npcs:
                removed_npcs.append(npc)
                self.__remove_character(npc, message_count)
        return removed_npcs
    
    @utils.time_it
    def remove_character(self, npc: Character, message_count: int):
        if self.__npcs_in_conversation.contains_character(npc):
            self.__remove_character(npc, message_count)
    
    @utils.time_it
    def __remove_character(self, npc: Character, message_count: int):
        self.__npcs_in_conversation.remove_character(npc, message_count)
        self.__ingame_events.append(f"{npc.name} has left the conversation.")
        self.__have_actors_changed = True

    @utils.time_it
    def get_time_group(self) -> str:
        return get_time_group(self.__ingame_time)
    
    @utils.time_it
    def update_context(self, location: str | None, in_game_time: int | None, custom_ingame_events: list[str] | None, weather: str | None, npcs_nearby: list[dict[str, Any]] | None, custom_context_values: dict[str, Any], config_settings: dict[str, Any] | None, game_days: float | None = None):
        self.__custom_context_values = custom_context_values

        # Store game_days if provided
        if game_days is not None:
            self.__game_days = game_days

        if location:
            if location != '':
                self.__location = location
            else:
                if self.__game.base_game == GameEnum.FALLOUT4:
                    self.__location: str = 'the Commonwealth'
                else:
                    self.__location: str = "Skyrim"
            if self.__prev_location is None:
                self.__prev_location = self.__location
                self.__ingame_events.append(f"The location is now {self.__location}.")
            elif self.__location != self.__prev_location:
                self.__prev_location = self.__location
                self.__ingame_events.append(f"The location is now {location}.")
        
        if in_game_time is not None:
            self.__ingame_time = in_game_time
            in_game_time_twelve_hour = in_game_time - 12 if in_game_time > 12 else in_game_time
            if self.__hourly_time:
                current_time: tuple[str | None, str] = str(in_game_time_twelve_hour), get_time_group(in_game_time)
            else:
                current_time: tuple[str | None, str] = None, get_time_group(in_game_time)

            if (current_time != self.__prev_game_time) and (self.__prev_game_time != None):
                self.__prev_game_time = current_time
                if self.__hourly_time:
                    self.__ingame_events.append(f"The time is {current_time[0]} {current_time[1]}.")
                else:
                    self.__ingame_events.append(f"The conversation now takes place {current_time[1]}.")

        if weather != self.__weather and weather is not None:
            if self.__weather != "":
                self.__ingame_events.append(weather)
            self.__weather = weather

        if npcs_nearby:
            npcs_nearby = self.__hide_unknown_given_names(npcs_nearby)

        # Update nearby NPCs in the Characters manager (only when game sends new data)
        if npcs_nearby is not None:
            self.__npcs_in_conversation.set_nearby_npcs(npcs_nearby)
        
        # Add vision hints to in-game events
        self.__vision_hints = ''
        if self.get_custom_context_value(communication_constants.KEY_CONTEXT_CUSTOMVALUES_VISION_HINTSNAMEARRAY) and self.get_custom_context_value(communication_constants.KEY_CONTEXT_CUSTOMVALUES_VISION_HINTSDISTANCEARRAY):
            self.set_vision_hints(
                str(self.get_custom_context_value(communication_constants.KEY_CONTEXT_CUSTOMVALUES_VISION_HINTSNAMEARRAY)), 
                str(self.get_custom_context_value(communication_constants.KEY_CONTEXT_CUSTOMVALUES_VISION_HINTSDISTANCEARRAY)))
            self.__ingame_events.append(self.__vision_hints)
        elif npcs_nearby:
            # Sort by distance and list names (nearest to furthest)
            sorted_npcs = sorted(npcs_nearby, key=lambda x: float(x.get('distance', 0)))
            seen_names = [npc['name'] for npc in sorted_npcs if 'name' in npc and not npc.get('heard_only', False)]
            heard_names = [npc['name'] for npc in sorted_npcs if 'name' in npc and npc.get('heard_only', False)]
            # the same name is tracked separately for seen and heard, so that coming into view is reported as a change
            nearby_names = seen_names + [f'{name} (heard)' for name in heard_names]
            # Only add event if the set of nearby NPCs has changed (not just order)
            if nearby_names and set(nearby_names) != set(self.__prev_nearby_npc_names):
                descriptions = []
                if seen_names:
                    descriptions.append("Other characters currently in sight (from nearest to furthest): " + ", ".join(seen_names))
                if heard_names:
                    descriptions.append("Can be heard nearby, but not seen: " + ", ".join(heard_names))
                self.__vision_hints = ". ".join(descriptions)
                self.__ingame_events.append(self.__vision_hints)
                self.__prev_nearby_npc_names = nearby_names
        elif npcs_nearby is not None and self.__prev_nearby_npc_names:
            # Tell the LLM when the characters it was told about are gone, or it keeps talking about them
            self.__ingame_events.append("No other characters can be seen or heard anymore.")
            self.__prev_nearby_npc_names = []

        if custom_ingame_events:
            self.__ingame_events.extend(self.clean_ingame_events(custom_ingame_events))

        if config_settings:
            self.__config_settings = config_settings
    
    @utils.time_it
    def __update_ingame_events_on_npc_change(self, npc: Character):
        current_stats: Character = self.__npcs_in_conversation.get_character_by_name(npc.name)
        #Is in Combat
        if current_stats.is_in_combat != npc.is_in_combat:
            name = 'The player' if npc.is_player_character else npc.name
            if npc.is_in_combat:
                self.__ingame_events.append(f"{name} is now in combat!")
            else:
                self.__ingame_events.append(f"{name} is no longer in combat.")
        activity_event = self.get_activity_change_event('The player' if npc.is_player_character else npc.name, self.get_activity(current_stats), self.get_activity(npc))
        if activity_event:
            self.__ingame_events.append(activity_event)
        if not npc.is_player_character:
            objects_event = self.get_nearby_objects_change_event(npc.name, self.get_nearby_objects(current_stats), self.get_nearby_objects(npc))
            if objects_event:
                self.__ingame_events.append(objects_event)
        #update custom  values
        try:
            if (current_stats.get_custom_character_value("mantella_actor_pos_x") is not None and
                npc.get_custom_character_value("mantella_actor_pos_x") is not None and
                current_stats.get_custom_character_value("mantella_actor_pos_x") != npc.get_custom_character_value("mantella_actor_pos_x")):
                current_stats.set_custom_character_value("mantella_actor_pos_x", npc.get_custom_character_value("mantella_actor_pos_x"))

            if (current_stats.get_custom_character_value("mantella_actor_pos_y") is not None and
                npc.get_custom_character_value("mantella_actor_pos_y") is not None and
                current_stats.get_custom_character_value("mantella_actor_pos_y") != npc.get_custom_character_value("mantella_actor_pos_y")):
                current_stats.set_custom_character_value("mantella_actor_pos_y", npc.get_custom_character_value("mantella_actor_pos_y"))
        except Exception as e:
            logger.error(f"Updating custom values failed: {e}")
        if not npc.is_player_character:
            player_name = "the player"
            player = self.__npcs_in_conversation.get_player_character()
            if player:
                player_name = player.name
            #Is attacking player
            if current_stats.is_enemy != npc.is_enemy:
                if npc.is_enemy: 
                    # TODO: review if pronouns can be replaced with "they"
                    self.__ingame_events.append(f"{npc.name} is attacking {player_name}. This is either because {npc.personal_pronoun_subject} is an enemy or {player_name} has attacked {npc.personal_pronoun_object} first.")
                else:
                    self.__ingame_events.append(f"{npc.name} is no longer attacking {player_name}.")
            #Relationship rank
            if current_stats.relationship_rank != npc.relationship_rank:
                trust = self.__get_trust(npc)
                self.__ingame_events.append(f"{player_name} is now {trust} to {npc.name}.")
    
    @staticmethod
    def format_listing(listing: list[str]) -> str:
        """Returns a list of string concatenated by ',' and 'and' to be used in a text

        Args:
            listing (list[str]): the list of strings

        Returns:
            str: A natural language listing. Returns an empty string if listing is empty, returns the the string if length of listing is 1
        """
        if len(listing) == 0:
            return ""
        elif len(listing) == 1:
            return listing[0]
        else:
            return ', '.join(listing[:-1]) + ' and ' + listing[-1]
       
    @utils.time_it
    def __get_trust(self, npc: Character) -> str:
        """Calculates the trust of a NPC towards the player

        Args:
            npc (Character): the NPC to calculate the trust for

        Returns:
            str: a natural text representing the trust
        """
        # BUG: this measure includes radiant conversations, 
        # so "trust" is accidentally increased even when an NPC hasn't spoken with the player
        trust_level = conversation_log.get_conversation_log_length(npc, self.__world_id)
        trust = 'a stranger'
        if npc.relationship_rank == 0:
            if trust_level < 1:
                trust = 'a stranger'
            elif trust_level < 10:
                trust = 'an acquaintance'
            elif trust_level < 50:
                trust = 'a friend'
            elif trust_level >= 50:
                trust = 'a close friend'
        elif npc.relationship_rank == 4:
            trust = 'a lover'
        elif npc.relationship_rank > 0:
            trust = 'a friend'
        elif npc.relationship_rank < 0:
            trust = 'an enemy'
        return trust
    
    @utils.time_it
    def __get_trusts(self) -> str:
        """Calculates the trust towards the player for all NPCs in the conversation

        Args:
            player_name (str, optional): _description_. Defaults to "". The name of the player, if empty string treated as if the player is not in the conversation

        Returns:
            str: A combined natural text describing their relationship towards the player, empty if there is no player 
        """
        # if player_name == "" or len(self.__npcs_in_conversation) < 1:
        #     return ""
        
        relationships = []
        for npc in self.__npcs_in_conversation.get_non_player_characters():
            trust = self.__get_trust(npc)
            relationships.append(f"{trust} to {npc.name}")
        
        return Context.format_listing(relationships)
       
    @utils.time_it
    def get_character_names_as_text(self, include_player: bool, include_nearby: bool = False, nearby_only: bool = False) -> str:
        """Gets the names of the NPCs in the conversation as a natural language list

        Args:
            include_player (bool): If True, includes the player in the list
            include_nearby (bool): If True, includes nearby NPCs in the list
            nearby_only (bool): If True, only includes nearby NPCs (not in conversation)

        Returns:
            str: text containing the names concatenated by ',' and 'and'
        """
        names = self.__npcs_in_conversation.get_all_names_w_nearby(
            include_player=include_player,
            include_nearby=include_nearby,
            nearby_only=nearby_only
        )
        return Context.format_listing(names)
    
    @utils.time_it
    def __get_bios_text(self) -> str:
        """Gets the bios of all characters in the conversation

        Returns:
            str: the bios concatenated together into a single string
        """
        bio_descriptions = []
        for character in self.__npcs_in_conversation.get_non_player_characters():
            if len(self.__npcs_in_conversation) == 1:
                bio_descriptions.append(character.bio)
            else:
                bio_descriptions.append(f"{character.name}: {character.bio}")
        return "\n\n".join(bio_descriptions)
    
    @utils.time_it
    def __get_npc_equipment_text(self) -> str:
        """Gets the equipment description of all npcs in the conversation

        Returns:
            str: the equipment descriptions concatenated together into a single string
        """
        equipment_descriptions = []
        for character in self.__npcs_in_conversation.get_non_player_characters():
                equipment_descriptions.append(character.equipment.get_equipment_description(character.name))
                notable_items_description = self.get_notable_items_description(character.name, character.get_custom_character_value(communication_constants.KEY_ACTOR_NOTABLEITEMS),
                                                                               character.get_custom_character_value(communication_constants.KEY_ACTOR_CARRIEDKINDS),
                                                                               character.get_custom_character_value(communication_constants.KEY_ACTOR_CARRIESNOTHING))
                if notable_items_description:
                    equipment_descriptions.append(notable_items_description)
                activity = self.get_activity(character)
                if activity:
                    equipment_descriptions.append(f"{character.name} is currently {activity}.")
                equipment_descriptions.append(self.get_nearby_objects_description(character.name, self.get_nearby_objects(character)))
                equipment_descriptions.append(self.get_owned_items_description(character.name, character.get_custom_character_value(communication_constants.KEY_ACTOR_OWNEDITEMS), self.__can_permit_taking()))
        return " ".join(description for description in equipment_descriptions if description)

    def add_ingame_event(self, event: str) -> None:
        """Adds an event that the NPCs are told about with the next exchange"""
        if event:
            self.__ingame_events.append(event)

    def __can_permit_taking(self) -> bool:
        """Whether NPCs have the PermitTaking action at their disposal"""
        disabled_actions = getattr(self.__config, 'disabled_actions', None) or []
        return bool(getattr(self.__config, 'advanced_actions_enabled', False)) and 'permittaking' not in [str(action).lower() for action in disabled_actions]

    @staticmethod
    def get_owned_items_description(name: str, items: Any, can_permit_taking: bool = False) -> str:
        """The items lying or hanging around an NPC that belong to them, which the player would steal by taking them (see PermitTaking)"""
        if not isinstance(items, list):
            return ''
        listed = [str(item).strip() for item in items if str(item).strip()]
        if not listed:
            return ''
        description = f"Belongs to {name} nearby: {', '.join(listed)}."
        if can_permit_taking:
            # Without this, LLMs tend to agree in words only, which leaves taking the items a theft in the game
            description += (f" Taking any of it is stealing until {name} uses the PermitTaking action for it. Saying yes is not enough: "
                            f"whenever {name} agrees to let someone have some of it, they use PermitTaking in that same response.")
        return description

    @staticmethod
    def get_companion_note(player_name: str, npc_name: str, purpose: str, destination: str, location: str) -> str:
        """Tells an NPC who is traveling with the player why, and that they go back to their own life once that is done"""
        purpose_text = purpose.strip().rstrip('.') if purpose and purpose.strip() else f'coming along with {player_name}'
        end = f'once that is done (when they reach {destination})' if destination else 'once that is done'
        note = (f"\n\n{npc_name} is traveling with {player_name}: {purpose_text}. {npc_name} has a life of their own and only came along for this: "
                f"{end}, or if {player_name} no longer needs them, {npc_name} says goodbye, stops following and goes back to their own life.")
        if destination and location and (destination.lower() in location.lower() or location.lower() in destination.lower()):
            note += f" They have now reached {destination}."
        return note

    def __hide_unknown_given_names(self, npcs_nearby: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Nearby characters that go by a name they gave themselves (see TellName) are only listed under it if someone in the
        conversation has met them. Otherwise they are listed under the game's name for them (eg "Fisherman")"""
        try:
            if not any(npc.get('base_name') and npc.get('base_name') != npc.get('name') for npc in npcs_nearby):
                return npcs_nearby
            given_names = NpcRecords(conversation_log.game_path, self.__world_id).get_given_names()
            non_player_chars = self.__npcs_in_conversation.get_non_player_characters()
            records = NpcRecords(conversation_log.game_path, self.__world_id)
            met_names = [character.name for character in self.__npcs_in_conversation.get_all_characters()]
            # whoever talks with someone that goes by a given name learns it
            records.add_known_names([character.ref_id for character in non_player_chars], [name for name in met_names if name in given_names])
            for character in non_player_chars:
                met_names += records.get_known_names(character.ref_id)
            memories = self.__rememberer.get_prompt_text(non_player_chars, self.__world_id) if non_player_chars else ''
            return self.get_nearby_npcs_as_known(npcs_nearby, given_names, memories, met_names)
        except Exception as e:
            logger.warning(f'Could not check which nearby characters are known by name: {e}')
            return npcs_nearby

    @staticmethod
    def get_nearby_npcs_as_known(npcs_nearby: list[dict[str, Any]], given_names: list[str], memories: str, met_names: list[str]) -> list[dict[str, Any]]:
        """Replaces the name a nearby character gave themselves with the game's name for them, unless the name appears in the
        memories of those in the conversation or belongs to someone in it"""
        result = []
        for npc in npcs_nearby:
            name, base_name = npc.get('name'), npc.get('base_name')
            is_given_name = isinstance(name, str) and isinstance(base_name, str) and base_name.strip() and base_name != name and name in given_names
            if is_given_name and name not in met_names and not re.search(r'\b' + re.escape(name) + r'\b', memories or ''):
                npc = {**npc, 'name': base_name.strip()}
            result.append(npc)
        return result

    @staticmethod
    def get_activity(character: Character) -> str | None:
        """What a character is busy with as reported by the game (eg "mining with a pickaxe"), '' if nothing in particular. None if the game did not say"""
        activity = character.get_custom_character_value(communication_constants.KEY_ACTOR_ACTIVITY)
        if not isinstance(activity, str):
            return None
        return activity.strip()

    @staticmethod
    def get_activity_change_event(name: str, old_activity: str | None, new_activity: str | None) -> str:
        """An event telling the NPCs that a character started or stopped doing something (eg mining, sitting down)"""
        if old_activity is None or new_activity is None or old_activity == new_activity:
            return ''
        if new_activity:
            return f"{name} is now {new_activity}."
        return f"{name} is no longer {old_activity}."

    @staticmethod
    def get_nearby_objects(npc: Character) -> list[str] | None:
        """The notable objects around an NPC as reported by the game (eg "a burning campfire (3 m)"). None if the game did not look"""
        if npc.get_custom_character_value(communication_constants.KEY_ACTOR_NEARBYOBJECTSCHECKED) is not True:
            return None
        objects = npc.get_custom_character_value(communication_constants.KEY_ACTOR_NEARBYOBJECTS)
        if not isinstance(objects, list):
            return []
        return [str(item).strip() for item in objects if str(item).strip()]

    @staticmethod
    def get_nearby_objects_description(name: str, objects: list[str] | None) -> str:
        if not objects:
            return ''
        return f"Notable things around {name}: {', '.join(objects)}."

    @staticmethod
    def get_nearby_objects_change_event(name: str, old_objects: list[str] | None, new_objects: list[str] | None) -> str:
        """An event telling the NPC that what is around them has changed (eg the campfire went out, or they moved elsewhere).
        Distances alone changing is not reported"""
        if old_objects is None or new_objects is None:
            return ''
        def kinds(objects: list[str]) -> set[str]:
            return {re.sub(r'\s*\(\d+ m\)$', '', item) for item in objects}
        if kinds(old_objects) == kinds(new_objects):
            return ''
        if not new_objects:
            return f"There is nothing of note around {name} anymore."
        return f"Notable things around {name} now: {', '.join(new_objects)}."

    @staticmethod
    def get_notable_items_description(name: str, notable_items: Any, carried_kinds: Any = None, carries_nothing: Any = None) -> str:
        """Describes the notable things an NPC carries (a lot of gold, notes, maps, keys, valuables) and what else they have, as reported by the game

        Args:
            name (str): the name of the NPC
            notable_items (Any): the list of notable item names the game sent for the NPC, if any
            carried_kinds (Any): the list of the kinds of things the NPC carries besides what they wear and wield ("food", "potions", ...), if sent
            carries_nothing (Any): True if the game reported that the NPC carries nothing besides what they wear and wield

        Returns:
            str: sentences for the prompt, empty if the game sent nothing about it
        """
        def to_list(value: Any) -> list[str]:
            if not isinstance(value, list):
                return []
            return [str(item).strip() for item in value if str(item).strip()]

        items = to_list(notable_items)
        kinds = to_list(carried_kinds)
        sentences: list[str] = []
        if items:
            sentences.append(f"{name} carries: {', '.join(items)}. These are {name}'s own belongings, which {name} knows about and may bring up now and then where it fits the conversation, without having to.")
        if kinds:
            sentences.append(f"Apart from what {name} wears and wields, {name} has these kinds of things with them: {', '.join(kinds)}. "
                             f"{name} only offers or mentions belongings of these kinds, and does not make up others.")
        elif carries_nothing is True and not items:
            sentences.append(f"{name} carries nothing apart from what they wear and wield, so {name} has nothing to give, lend or trade, and says so if asked.")
        return " ".join(sentences)

    @utils.time_it
    def __get_action_texts(self, actions: list[Action]) -> str:
        """Generates the prompt text for the available actions

        Args:
            actions (list[Action]): the list of possible actions. Already filtered for conversation type and config choices

        Returns:
            str: the text for the {actions} variable
        """
        result = ""
        for a in actions:
            if a.prompt_text:
                result += a.prompt_text.format(key=a.keyword) + "\n"
        if result and len(self.__npcs_in_conversation.get_non_player_characters()) > 1:
            result += "Both the action prefix and NPC name need colons to be valid, e.g. 'CharacterName: Action: Lead the way.'\n"
        return result
    
    @staticmethod
    def trim_oldest_memories(conversation_summaries: str) -> tuple[str, int]:
        """Removes the oldest memories (roughly an eighth of them, at least one per NPC) from the summaries text of a prompt

        Each memory is a single line, optionally preceded by a timestamp line (eg "[Day 42, 5 in the evening]").
        Headers and the markers that separate the memories of different NPCs are kept.

        Returns:
            tuple[str, int]: the trimmed text, and the number of memories removed (0 if there is nothing left to remove)
        """
        def is_structural(line: str) -> bool:
            stripped = line.strip()
            return stripped.startswith('Below is a summary of past events') or stripped.startswith('(This is the') or stripped.startswith('[This is the')

        def is_timestamp(line: str) -> bool:
            stripped = line.strip()
            return stripped.startswith('[Day ') and stripped.endswith(']')

        lines = conversation_summaries.split('\n')
        # Group the lines into sections (one per NPC), each a list of memories made up of the indices of their lines
        sections: list[list[list[int]]] = [[]]
        pending_timestamp: int | None = None
        for index, line in enumerate(lines):
            if is_structural(line):
                sections.append([])
                pending_timestamp = None
            elif not line.strip():
                continue
            elif is_timestamp(line):
                pending_timestamp = index
            else:
                sections[-1].append(([pending_timestamp] if pending_timestamp is not None else []) + [index])
                pending_timestamp = None

        lines_to_remove: set[int] = set()
        removed_count = 0
        for memories in sections:
            if len(memories) <= 1: # always keep the most recent memory of an NPC (dropping everything is the last resort)
                continue
            count = min(max(1, len(memories) // 8), len(memories) - 1)
            for memory in memories[:count]:
                lines_to_remove.update(memory)
            removed_count += count

        if removed_count == 0:
            return conversation_summaries, 0
        return '\n'.join(line for index, line in enumerate(lines) if index not in lines_to_remove), removed_count

    @staticmethod
    def knows_player_name(npc: Character) -> bool:
        return knows_player_name(npc)

    @staticmethod
    def get_relationships_note(player_name: str, relationships: list[tuple[str, str]]) -> str:
        """Tells the LLM how each NPC stands with the player (eg "a stranger", "a friend"), which decides how far they trust them,
        eg whether they let the player see their belongings

        Args:
            player_name (str): the name of the player
            relationships (list[tuple[str, str]]): per NPC their name and what the player is to them

        Returns:
            str: a paragraph to add to the system prompt, empty if there are no NPCs
        """
        if not relationships or not player_name:
            return ''
        # "a stranger" is what the relationship is, not what to call the player: said that way, NPCs took it up as a form of address
        listing = Context.format_listing([f"to {npc_name}, {player_name} is {f'someone {npc_name} has just met' if trust == 'a stranger' else trust}"
                                          for npc_name, trust in relationships])
        return (f"\n\nHow they stand with {player_name}: {listing}. This decides how far they trust {player_name} with their secrets, gold "
                f"and valuables, unless the conversation changes their mind. Small favors, like sparing something cheap or a fair swap, do not "
                f"need a friendship, unless they dislike {player_name}.")

    @staticmethod
    def get_unknown_player_name_note(player_name: str, npc_names: list[str]) -> str:
        """Tells the LLM which NPCs do not know the player's name yet. The name is still in the prompt, so that the LLM knows
        who the player is, but NPCs who have not been told it do not use it

        Returns:
            str: a paragraph to add to the system prompt, empty if every NPC knows the name
        """
        if not npc_names or not player_name:
            return ''
        names = Context.format_listing(npc_names)
        verb = "does" if len(npc_names) == 1 else "do"
        return (f"\n\nNot everyone knows {player_name}'s name. {names} only {verb} if {player_name} has told it (in this conversation, or one "
                f"{names} remember{'s' if len(npc_names) == 1 else ''}), or if who {names} {'is' if len(npc_names) == 1 else 'are'} and what has happened in the story would have told them: "
                f"eg a courier sent to find {player_name}, fellow members of a guild {player_name} has joined, or someone who has sought "
                f"{player_name} out or been watching them. Otherwise {names} {verb} not call {player_name} by name, say it, or claim to have heard it. "
                f"Instead they talk to {player_name} without naming them, or use a term of address that suits who is speaking and the moment, going by "
                f"how {player_name} looks (eg their race, or what they wear or carry): such as friend, traveler, lad or lass, or a word for "
                f"{player_name}'s people. 'Stranger' is fine now and then, but they vary it rather than using the same word every time.")

    # The label of an option of Mantella's own dialogue menu (eg "Goodbye. (Remove from Mantella conversation)"): what the option
    # does in the mod, which is not part of what was said
    MANTELLA_DIALOGUE_OPTION = re.compile(r'\s*\([^()]*\bMantella\b[^()]*\)', re.IGNORECASE)

    @staticmethod
    def clean_ingame_events(events: list[str]) -> list[str]:
        """Leaves out events that only repeat another one (the game can report a line of vanilla dialogue twice), and the labels
        of Mantella's own dialogue options from lines of dialogue (keeping what was said: "Nick: Goodbye.; Fisherman: Goodbye")"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for event in events:
            if not isinstance(event, str):
                continue
            event = Context.MANTELLA_DIALOGUE_OPTION.sub('', event)
            normalized = ' '.join(event.split()).replace('; ', ';').lower()
            if not normalized.strip(' .;:') or normalized in seen:
                continue
            seen.add(normalized)
            cleaned.append(event)
        return cleaned

    @staticmethod
    def get_role_names_note(role_names: list[str], taken_names: list[str] | None = None) -> str:
        """Characters without a name of their own are known by what they are ("Fisherman", "bandit"). This is not their name:
        asked for it, they give a fitting personal name, which their memories then keep

        Returns:
            str: a paragraph to add to the system prompt, empty if every NPC has a name of their own
        """
        if not role_names:
            return ''
        names = Context.format_listing(role_names)
        verb = 'is' if len(role_names) == 1 else 'are'
        return (f"\n\n{names} {verb} only what people call someone like them, not a personal name. Each of them has a name of their own, "
                f"fitting their race and background: if asked, they give it (and keep it from then on, as their memories record it) or keep it to "
                f"themselves, but never introduce themselves as {names}.{Context.get_taken_names_note(taken_names)}")

    @staticmethod
    def get_taken_names_note(taken_names: list[str] | None) -> str:
        """Names that belong to someone else already, which an NPC giving themselves a name does not pick.
        The most recent ones are listed, as the list could grow long over a playthrough"""
        names: list[str] = []
        for name in taken_names or []:
            name = str(name or '').strip()
            if name and name.casefold() not in [listed.casefold() for listed in names]:
                names.append(name)
        if not names:
            return ''
        return f" The name they give is one that nobody else goes by. Taken already: {', '.join(names[-Context.MAX_TAKEN_NAMES_LISTED:])}."

    @staticmethod
    def get_numbered_names_note(names: list[str]) -> str:
        """The game tells characters that share a name apart by a number ("bandit", "bandit 2"). Such a name is a label and not
        what the character is called, which the LLM is told so that no one says "bandit 2" out loud

        Args:
            names (list[str]): the names of the NPCs in the conversation

        Returns:
            str: a paragraph to add to the system prompt, empty if no name is numbered
        """
        numbered_names = [name for name in names if utils.get_name_without_number(name) != name]
        if not numbered_names:
            return ''
        return ("\n\nSome of the characters share a name and are told apart by a number (" + ', '.join(numbered_names) + "). "
                "The number is only a label for marking who is speaking. It is not part of anyone's name: characters never say the number, "
                "and never use these labels as names when talking to or about each other. They speak as people who know each other would.")

    @utils.time_it
    def generate_system_message(self, prompt: str, actions_for_prompt: list[Action]) -> str:
        """Fills the variables in the prompt with the values calculated from the context

        Args:
            prompt (str): The conversation specific system prompt to fill
            actions_for_prompt (list[Action]): the list of possible actions

        Returns:
            str: the filled prompt
        """
        player: Character | None = self.__npcs_in_conversation.get_player_character()
        player_name = ""
        player_description = self.__config.player_character_description
        player_equipment = ""
        player_gender = ""
        player_race = ""
        if player:
            player_name = player.name
            player_equipment = player.equipment.get_equipment_description('')
            player_gender = player.gender
            player_race = player.race
            game_sent_description = player.get_custom_character_value(communication_constants.KEY_ACTOR_PC_DESCRIPTION)
            if game_sent_description and game_sent_description != "":
                player_description = game_sent_description
        if self.npcs_in_conversation.last_added_character:
            name: str = self.npcs_in_conversation.last_added_character.name
            gender: str = self.npcs_in_conversation.last_added_character.gender
            race: str = self.npcs_in_conversation.last_added_character.race
        else:
            name = self.get_character_names_as_text(False)
            gender = ""
            race = ""
        names = self.get_character_names_as_text(False)
        names_w_player = self.get_character_names_as_text(True)
        bios = self.__get_bios_text()
        trusts = self.__get_trusts()
        equipment = self.__get_npc_equipment_text()
        non_player_chars = self.__npcs_in_conversation.get_non_player_characters()
        genders = get_genders_text(non_player_chars)
        races = get_races_text(non_player_chars)
        genders_and_races = get_genders_and_races_text(non_player_chars)
        location = self.__location
        self.__prev_location = location
        weather = self.__weather
        time = self.__ingame_time - 12 if self.__ingame_time > 12 else self.__ingame_time
        time_group = get_time_group(self.__ingame_time)
        
        # Calculate current day number from game_days
        current_day = int(self.__game_days) if self.__game_days > 1 else 1
        
        if self.__hourly_time:
            self.__prev_game_time = str(time), time_group
        else:
            self.__prev_game_time = None, time_group
        conversation_summaries = self.__rememberer.get_prompt_text(non_player_chars, self.__world_id)
        
        # Only include legacy action prompts if advanced actions are disabled
        actions = self.__get_action_texts(actions_for_prompt) if not self.__config.advanced_actions_enabled else ""

        have_bios_been_dropped = False
        have_summaries_been_dropped = False
        dropped_memory_count = 0
        max_prompt_tokens = int(round(self.__client.token_limit * self.TOKEN_LIMIT_PERCENT, 0))
        logger.log(23, f'Maximum size of prompt is {self.__client.token_limit} x {self.TOKEN_LIMIT_PERCENT} = {max_prompt_tokens} tokens.')

        numbered_names_note = self.get_numbered_names_note([character.name for character in non_player_chars])
        # the game reports whether an NPC is unique (has a name of their own). Older versions of the mod do not, which leaves this out
        role_names = [utils.get_name_without_number(character.name) for character in non_player_chars
                      if character.get_custom_character_value(communication_constants.KEY_ACTOR_ISUNIQUE) is False]
        if role_names:
            # names they do not pick for themselves: those other NPCs gave themselves, and those of everyone else in the conversation
            taken_names = NpcRecords(conversation_log.game_path, self.__world_id).get_given_names()
            taken_names += [character.name for character in self.npcs_in_conversation.get_all_characters() if utils.get_name_without_number(character.name) not in role_names]
            numbered_names_note += self.get_role_names_note(role_names, taken_names)
        if player:
            numbered_names_note += self.get_unknown_player_name_note(player.name, [character.name for character in non_player_chars if not self.knows_player_name(character)])
            numbered_names_note += self.get_relationships_note(player.name, [(character.name, self.__get_trust(character)) for character in non_player_chars])
            records = NpcRecords(conversation_log.game_path, self.__world_id)
            for character in non_player_chars:
                companion = records.get_companion(character.ref_id)
                if companion:
                    numbered_names_note += self.get_companion_note(player.name, character.name, str(companion.get('purpose') or ''),
                                                                   str(companion.get('destination') or ''), self.__location)

        def build_prompt(bios_text: str, summaries_text: str) -> str:
            return prompt.format(
                player_name = player_name,
                player_description = player_description,
                player_equipment = player_equipment,
                player_gender = player_gender,
                player_race = player_race,
                name=name,
                names=names,
                names_w_player = names_w_player,
                bio=bios_text,
                bios=bios_text, 
                trust=trusts,
                gender=gender,
                race=race,
                genders=genders,
                races=races,
                genders_and_races=genders_and_races,
                equipment = equipment,
                location=location,
                weather = weather,
                time=time,
                current_day=current_day,
                time_group=time_group, 
                language=self.__language['language'], 
                conversation_summary=summaries_text,
                conversation_summaries=summaries_text,
                actions = actions
                ) + numbered_names_note

        result = build_prompt(bios, conversation_summaries)
        # If the prompt is too long, forget the oldest memories first rather than all of them at once
        while self.__client.is_too_long(result, self.TOKEN_LIMIT_PERCENT):
            trimmed_summaries, removed_count = self.trim_oldest_memories(conversation_summaries)
            if removed_count == 0:
                break
            conversation_summaries = trimmed_summaries
            dropped_memory_count += removed_count
            result = build_prompt(bios, conversation_summaries)

        if self.__client.is_too_long(result, self.TOKEN_LIMIT_PERCENT):
            have_summaries_been_dropped = True
            result = build_prompt(bios, "")
            if self.__client.is_too_long(result, self.TOKEN_LIMIT_PERCENT):
                have_bios_been_dropped = True
                result = build_prompt("", "")
        
        logger.log(23, f'Prompt sent to LLM ({self.__client.get_count_tokens(result)} tokens): {result.strip()}')
        if dropped_memory_count > 0 and not have_summaries_been_dropped:
            logger.warning(f'The memories of the NPCs selected could not fully fit into the maximum prompt size of {max_prompt_tokens} tokens. The {dropped_memory_count} oldest memories have been left out of this conversation.')
        if have_summaries_been_dropped and have_bios_been_dropped:
            logger.warning(f'Both the bios and summaries of the NPCs selected could not fit into the maximum prompt size of {int(round(self.__client.token_limit * self.TOKEN_LIMIT_PERCENT, 0))} tokens. NPCs will not remember previous conversations and will have limited knowledge of who they are.')
        elif have_summaries_been_dropped:
            logger.warning(f'The summaries of the NPCs selected could not fit into the maximum prompt size of {int(round(self.__client.token_limit * self.TOKEN_LIMIT_PERCENT, 0))} tokens. NPCs will not remember previous conversations.')
        return result
    
