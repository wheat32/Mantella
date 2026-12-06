#include <cstdint> // For fixed-width integer types
#include <map>     // For std::map
#include <set>     // For std::set
#include <string>  // For std::string
#include <vector>  // For std::vector

#include "MantellaDialogueIniConfig.h"
#include "MantellaPapyrusInterface.h"
#include "PCH.h"
#include "json.h" // Include nlohmann/json library
#include "logger.h"

using json = nlohmann::json;

int port;

namespace Hooks
{

namespace
{
constexpr RE::FormID PARTICIPANTS_LIST_FORM_ID = 0xE4537;

// Call sites of the subtitle function that get hooked (Address Library IDs and offsets into those functions)
constexpr std::uint64_t FIRST_CALL_SITE_SE_ID = 19119;
constexpr std::uint64_t FIRST_CALL_SITE_AE_ID = 19521;
constexpr int FIRST_CALL_SITE_OFFSET = 0x2B2;
constexpr std::uint64_t SECOND_CALL_SITE_SE_ID = 36543;
constexpr std::uint64_t SECOND_CALL_SITE_AE_ID = 37544;
constexpr int SECOND_CALL_SITE_SE_OFFSET = 0x8EC;
constexpr int SECOND_CALL_SITE_AE_OFFSET = 0x8C2;
} // namespace

// -------------------------------------------------------------------------
// A small POD struct to store a single exchange: player's line, NPC's line,
// and the Skyrim in-game time at which it was recorded.
// -------------------------------------------------------------------------
struct DialogueLine
{
    std::string playerLine;
    std::string playerName;
    std::string npcLine;
    std::string npcName;
    float gameTimeHours;
};

inline void to_json(json& j, const DialogueLine& line)
{
    j = json{{"playerName", line.playerName},
             {"playerQuery", line.playerLine},
             {"npcName", line.npcName},
             {"npcResponse", line.npcLine},
             {"gameTimeHours", line.gameTimeHours}};
}

inline void from_json(const json& j, DialogueLine& line)
{
    j.at("playerName").get_to(line.playerName);
    j.at("playerQuery").get_to(line.playerLine);
    j.at("npcName").get_to(line.npcName);
    j.at("npcResponse").get_to(line.npcLine);
    j.at("gameTimeHours").get_to(line.gameTimeHours);
}

bool IsGreeting(std::string msg)
{
    std::string greetings[] = {"Hello", "CYRGenericHello", "DialogueGenericHello"};
    for (std::string greeting : greetings)
    {
        if (msg == greeting)
        {
            return true;
        }
    }
    return false;
}

static bool IsEnabled()
{
    return MantellaPapyrusInterface::GetMantellaEnableVanillaDialogueAwareness();
}

// -------------------------------------------------------------------------
// A simple helper to fetch current game time in hours.
// -------------------------------------------------------------------------
static float GetCurrentGameTimeHours()
{
    RE::Calendar* calendar = RE::Calendar::GetSingleton();
    return calendar != nullptr ? calendar->GetHoursPassed() : 0.0f;
}

// -------------------------------------------------------------------------
// MantellaDialogueTracker:
// - holds the participants list form
// - tracks if there's an internal error
// - stores unsent dialogue lines in a map keyed by Actor form ID
// -------------------------------------------------------------------------
struct MantellaDialogueTracker
{
    static inline RE::BGSListForm* aParticipants;
    static inline bool DialogueTrackerHasError = false;

    // Key = actor form ID, value = list of dialogue lines not yet added to Mantella
    static inline std::map<RE::FormID, std::vector<DialogueLine>> s_dialogueHistory{};

    // We use std::set instead of std::unordered_set
    static inline std::set<RE::FormID> s_lastParticipants{};

    static void Setup()
    {
        RE::TESDataHandler* dataHandler = RE::TESDataHandler::GetSingleton();
        if (dataHandler == nullptr)
        {
            logger::error("!!! MantellaDialogueTracker::Setup: TESDataHandler is null!");
            DialogueTrackerHasError = true;
            return;
        }
        aParticipants = dataHandler->LookupForm<RE::BGSListForm>(PARTICIPANTS_LIST_FORM_ID, "Mantella.esp");
        if (aParticipants == nullptr)
        {
            logger::error("!!! MantellaDialogueTracker::Setup: aParticipants is null!");
            DialogueTrackerHasError = true;
            return;
        }
    }

    // ---------------------------------------------------------------------
    // Helper: check if the conversation is considered "running" by looking
    // at the participants list.
    // ---------------------------------------------------------------------
    static bool IsConversationRunning()
    {
        if (aParticipants == nullptr || DialogueTrackerHasError)
        {
            return false;
        }
        RE::BSTArray<RE::FormID>* scriptAddedForms = aParticipants->scriptAddedTempForms;
        if (scriptAddedForms == nullptr)
        {
            return false;
        }
        return scriptAddedForms->empty() == false;
    }

    // ---------------------------------------------------------------------
    // Helper: checks if a given actor is listed in the current participants form list.
    // ---------------------------------------------------------------------
    static bool IsActorInConversation(RE::Actor* a_actor)
    {
        if (a_actor == nullptr || aParticipants == nullptr || DialogueTrackerHasError)
        {
            return false;
        }
        RE::FormID formID = a_actor->GetFormID();
        RE::BSTArray<RE::FormID>* scriptAddedForms = aParticipants->scriptAddedTempForms;
        if (scriptAddedForms == nullptr)
        {
            return false;
        }
        for (RE::FormID& actorInConvFormId : *scriptAddedForms)
        {
            if (actorInConvFormId == formID)
            {
                return true;
            }
        }
        return false;
    }

    // ---------------------------------------------------------------------
    // Called when a conversation starts.
    // ---------------------------------------------------------------------
    static void OnConversationStarted()
    {
        if (DialogueTrackerHasError || aParticipants == nullptr)
        {
            return;
        }
        // Clear previous participants
        s_lastParticipants.clear();
        // For each form in the participants, replay old lines if any
        RE::BSTArray<RE::FormID>* scriptAddedForms = aParticipants->scriptAddedTempForms;
        if (scriptAddedForms == nullptr)
        {
            return;
        }
        for (RE::FormID& formID : *scriptAddedForms)
        {
            s_lastParticipants.insert(formID);
            // See if we have stored lines for this participant
            auto it = s_dialogueHistory.find(formID);
            if (it == s_dialogueHistory.end())
            {
                continue;
            }
            SendAndDiscardCapturedDialogue(it);
        }
    }

    // Sends the dialogue that was captured when not in a conversation to Mantella and removes it from the backlog
    static void SendAndDiscardCapturedDialogue(
        std::map<RE::FormID, std::vector<DialogueLine>>::iterator dialogueLineIterator)
    {
        if (dialogueLineIterator == s_dialogueHistory.end())
        {
            logger::warn("SendAndDiscardCapturedDialogue: Invalid iterator provided.");
            return;
        }
        // Log the NPC name if available
        if (dialogueLineIterator->second.empty() == false)
        {
            logger::debug("SendAndDiscardCapturedDialogue: Sending dialogue for NPC '%s'",
                          dialogueLineIterator->second.front().npcName.c_str());
        }
        // Concatenate all lines into a single string
        std::string concatenatedLines;
        for (DialogueLine& line : dialogueLineIterator->second)
        {
            concatenatedLines +=
                line.playerName + ": " + line.playerLine + ";\n " + line.npcName + ": " + line.npcLine + " ";
        }
        // Remove the trailing space, if any
        if (concatenatedLines.empty() == false && concatenatedLines.back() == ' ')
        {
            concatenatedLines.pop_back();
        }
        // Send a single Mantella event with the concatenated lines
        if (concatenatedLines.empty() == false)
        {
            MantellaPapyrusInterface::AddMantellaEvent(concatenatedLines.c_str());
        }
        // Erase the processed entry from dialogue history
        s_dialogueHistory.erase(dialogueLineIterator);
        logger::debug("Actor had captured dialogue. Sent it to mantella");
        logger::info("SendAndDiscardCapturedDialogue: Removed processed dialogue from history.");
    }

    // ---------------------------------------------------------------------
    // Called if a new participant joins mid-conversation.
    // ---------------------------------------------------------------------
    static void OnNewParticipant(RE::Actor* a_newActor)
    {
        if (a_newActor == nullptr || DialogueTrackerHasError)
        {
            return;
        }
        RE::FormID newFormID = a_newActor->GetFormID();
        auto it = s_dialogueHistory.find(newFormID);
        if (it == s_dialogueHistory.end())
        {
            return;
        }
        SendAndDiscardCapturedDialogue(it);
    }
};

// -------------------------------------------------------------------------
// ShowSubtitle hook:
// -------------------------------------------------------------------------
struct ShowSubtitle
{
    inline static std::string s_lastPlayerTopicText{};

    static bool HasAlreadyProcessed(std::string_view a_topicText)
    {
        return a_topicText == s_lastPlayerTopicText;
    }

    static void UpdateLastPlayerTopicText(std::string_view a_topicText)
    {
        s_lastPlayerTopicText = std::string(a_topicText);
    }

    static void AddDialogueExchangeAsync(const DialogueLine& exchange)
    {
        MantellaPapyrusInterface::AddMantellaEvent(exchange.playerName + ": " + exchange.playerLine + "; " +
                                                   exchange.npcName + ": " + exchange.npcLine);
    }

    static bool ShouldFilterDialoge(std::string playerLine, std::string npcLine, RE::TESTopicInfo* topicInfo)
    {
        if (HasAlreadyProcessed(playerLine))
        {
            return true;
        }
        if (std::find(MantellaDialogueIniConfig::config.PlayerLineBlacklist.begin(),
                      MantellaDialogueIniConfig::config.PlayerLineBlacklist.end(),
                      playerLine) != MantellaDialogueIniConfig::config.PlayerLineBlacklist.end())
        {
            logger::debug(" -> Filtered: Player Line Blacklist");
            return true;
        }
        if (std::find(MantellaDialogueIniConfig::config.NPCLineBlacklist.begin(),
                      MantellaDialogueIniConfig::config.NPCLineBlacklist.end(),
                      npcLine) != MantellaDialogueIniConfig::config.NPCLineBlacklist.end())
        {
            logger::debug(" -> Filtered: NPC Line Blacklist");
            return true;
        }
        if (topicInfo != nullptr && MantellaDialogueIniConfig::config.FilterNonUniqueGreetings &&
            IsGreeting(playerLine) && topicInfo->data.flags.any(RE::TOPIC_INFO_DATA::TOPIC_INFO_FLAGS::kSayOnce) == false)
        {
            logger::debug(" -> Filtered: Greeting ");
            return true;
        }
        if (topicInfo == nullptr && MantellaDialogueIniConfig::config.FilterNonUniqueGreetings &&
            IsGreeting(playerLine))
        {
            logger::error(" -> Error: Topic Info is null");
        }
        if (MantellaDialogueIniConfig::config.FilterShortReplies &&
            MantellaDialogueIniConfig::split(npcLine, ' ').size() <
                MantellaDialogueIniConfig::config.FilterShortRepliesMinWordCount)
        {
            logger::debug(" -> Filtered: Short reply");
            return true;
        }
        return false;
    }

    static RE::MenuTopicManager::Dialogue* GetDialogue()
    {
        RE::MenuTopicManager* topicManager = RE::MenuTopicManager::GetSingleton();
        if (topicManager == nullptr)
        {
            logger::error("!!! ShowSubtitle::thunk: MenuTopicManager is null!");
            return nullptr;
        }
        return topicManager->lastSelectedDialogue;
    }

    static inline bool ShouldLogHookConfirmation = true;

    // The hook function
    static void thunk(RE::SubtitleManager* a_this, RE::TESObjectREFR* a_speaker, const char* a_subtitle,
                      bool a_alwaysDisplay)
    {
        // Call original
        if (ShouldLogHookConfirmation == true)
        {
            logger::info("Hooking into dialogue system...");
        }
        func(a_this, a_speaker, a_subtitle, a_alwaysDisplay);
        if (ShouldLogHookConfirmation == true)
        {
            logger::info(" -> Success");
            ShouldLogHookConfirmation = false;
        }

        if (IsEnabled() == false)
        {
            logger::debug(" -> Mantella dialogue awareness is disabled.");
            return;
        }
        if (a_speaker == nullptr)
        {
            logger::error("!!! ShowSubtitle::thunk: a_speaker is null!");
            return;
        }
        RE::MenuTopicManager::Dialogue* dialogue = GetDialogue();
        if (dialogue == nullptr)
        {
            logger::error("!!! ShowSubtitle::thunk: Cannot get dialogue!");
            return;
        }
        const std::string currentPlayerTopicText = dialogue->topicText.c_str();
        if (currentPlayerTopicText.empty())
        {
            logger::warn("ShowSubtitle::thunk: currentPlayerTopicText is empty!");
            return;
        }
        // Build the NPC's response
        std::string npcLine;
        for (RE::DialogueResponse* response : dialogue->responses)
        {
            if (response != nullptr && response->text.empty() == false)
            {
                npcLine += (npcLine.empty() ? "" : " ") + std::string(response->text.c_str());
            }
        }
        RE::Actor* actor = skyrim_cast<RE::Actor*>(a_speaker);
        if (actor == nullptr)
        {
            logger::error("!!! ShowSubtitle::thunk: a_speaker is empty or not an actor! Line to be spoken was: {}", npcLine);
            return;
        }
        // Get the player's name
        RE::PlayerCharacter* player = RE::PlayerCharacter::GetSingleton();
        const char* playerName = "Player";
        if (player != nullptr && player->GetActorBase() != nullptr)
        {
            const char* name = player->GetActorBase()->GetName();
            if (name != nullptr && name[0] != '\0')
            {
                playerName = name;
            }
        }
        DialogueLine exchange = DialogueLine();
        exchange.playerLine = currentPlayerTopicText;
        exchange.playerName = playerName;
        exchange.npcLine = npcLine;
        exchange.npcName = actor->GetDisplayFullName();
        exchange.gameTimeHours = GetCurrentGameTimeHours();
        if (std::find(MantellaDialogueIniConfig::config.NPCNamesToIgnore.begin(),
                      MantellaDialogueIniConfig::config.NPCNamesToIgnore.end(),
                      exchange.npcName) != MantellaDialogueIniConfig::config.NPCNamesToIgnore.end())
        {
            logger::debug(" -> Ignored NPC from Ignorelist: {}", exchange.npcName);
            return;
        }
        bool conversationRunning = MantellaDialogueTracker::IsConversationRunning();
        bool actorInConversation = MantellaDialogueTracker::IsActorInConversation(actor);

        logger::info("({}): {}", exchange.playerName, exchange.playerLine);
        logger::info("({}): {}", exchange.npcName, exchange.npcLine);

        if (ShouldFilterDialoge(currentPlayerTopicText, npcLine, dialogue->parentTopicInfo))
        {
            return;
        }

        if (conversationRunning == false)
        {
            if (MantellaDialogueTracker::DialogueTrackerHasError == false)
            {
                RE::FormID formID = actor->GetFormID();
                MantellaDialogueTracker::s_dialogueHistory[formID].push_back(exchange);
                logger::info("  -> Not in a conv: Stored dialogue line for later use");
            }
            else
            {
                logger::debug(" -> Dialogue tracker is in error state :( cannot save the exchange");
            }
        }
        else
        {
            if (actorInConversation)
            {
                AddDialogueExchangeAsync(exchange);
                logger::info("  -> Sent dialogue to Mantella");
            }
            else
            {
                AddDialogueExchangeAsync(exchange);
                logger::info("  -> Actor not in conversation, sent dialogue to Mantella anyways");
                if (MantellaDialogueTracker::DialogueTrackerHasError == false)
                {
                    RE::FormID formID = actor->GetFormID();
                    MantellaDialogueTracker::s_dialogueHistory[formID].push_back(exchange);
                    logger::info("  -> Actor not in a conv: Stored dialogue line for later use");
                }
            }
        }
        UpdateLastPlayerTopicText(currentPlayerTopicText);
    }

    // Original function pointer
    static inline REL::Relocation<decltype(thunk)> func;

    // Install
    static void Install()
    {
        std::array targets{std::make_pair(RELOCATION_ID(FIRST_CALL_SITE_SE_ID, FIRST_CALL_SITE_AE_ID), FIRST_CALL_SITE_OFFSET),
                           std::make_pair(RELOCATION_ID(SECOND_CALL_SITE_SE_ID, SECOND_CALL_SITE_AE_ID), OFFSET(SECOND_CALL_SITE_SE_OFFSET, SECOND_CALL_SITE_AE_OFFSET))};
        if (REL::Module::IsAE())
        {
            targets = std::array{std::make_pair(RELOCATION_ID(FIRST_CALL_SITE_AE_ID, FIRST_CALL_SITE_AE_ID), FIRST_CALL_SITE_OFFSET),
                                 std::make_pair(RELOCATION_ID(SECOND_CALL_SITE_AE_ID, SECOND_CALL_SITE_AE_ID), OFFSET(SECOND_CALL_SITE_AE_OFFSET, SECOND_CALL_SITE_AE_OFFSET))};
        }
        for (auto& [id, offset] : targets)
        {
            REL::Relocation<std::uintptr_t> target(id, offset);
            stl::write_thunk_call<ShowSubtitle>(target.address());
        }
    }
};

// Lines an NPC in the conversation says on their own (a warning, a remark, a taunt), outside the dialogue menu.
// Mantella is told about them, so that the NPC knows what they just said. Being caught picking a pocket is reported too.
class SpokenLineSink : public RE::BSTEventSink<RE::TESTopicInfoEvent>
{
public:
    static SpokenLineSink* GetSingleton()
    {
        static SpokenLineSink singleton;
        return &singleton;
    }

    static void Install()
    {
        RE::ScriptEventSourceHolder* holder = RE::ScriptEventSourceHolder::GetSingleton();
        if (holder == nullptr)
        {
            logger::error("!!! SpokenLineSink::Install: no event source holder");
            return;
        }
        holder->AddEventSink<RE::TESTopicInfoEvent>(GetSingleton());
        logger::info("Listening for lines that NPCs say on their own.");
    }

    RE::BSEventNotifyControl ProcessEvent(const RE::TESTopicInfoEvent* a_event,
                                          RE::BSTEventSource<RE::TESTopicInfoEvent>*) override
    {
        try
        {
            Handle(a_event);
        }
        catch (const std::exception& e)
        {
            logger::error("!!! SpokenLineSink: {}", e.what());
        }
        return RE::BSEventNotifyControl::kContinue;
    }

private:
    static constexpr std::string_view MANTELLA_PLUGIN_FILE = "Mantella.esp";
    static constexpr const char* DEFAULT_PLAYER_NAME = "the player";

    static std::string GetPlayerName()
    {
        RE::PlayerCharacter* player = RE::PlayerCharacter::GetSingleton();
        if (player != nullptr && player->GetActorBase() != nullptr)
        {
            const char* name = player->GetActorBase()->GetName();
            if (name != nullptr && name[0] != '\0')
            {
                return name;
            }
        }
        return DEFAULT_PLAYER_NAME;
    }

    static void Handle(const RE::TESTopicInfoEvent* a_event)
    {
        if (a_event == nullptr || a_event->type != RE::TESTopicInfoEvent::TopicInfoEventType::kTopicBegin)
        {
            return;
        }
        RE::TESObjectREFR* speaker = a_event->speakerRef.get();
        if (speaker == nullptr || speaker == RE::PlayerCharacter::GetSingleton())
        {
            return;
        }
        RE::Actor* actor = speaker->As<RE::Actor>();
        if (actor == nullptr || MantellaDialogueTracker::IsActorInConversation(actor) == false)
        {
            return;
        }
        RE::TESTopicInfo* topicInfo = RE::TESForm::LookupByID<RE::TESTopicInfo>(a_event->topicInfoFormID);
        if (topicInfo == nullptr || topicInfo->parentTopic == nullptr)
        {
            return;
        }
        // What Mantella itself has the NPC say is already known to it
        const RE::TESFile* file = topicInfo->GetFile(0);
        if (file != nullptr && file->GetFilename() == MANTELLA_PLUGIN_FILE)
        {
            return;
        }

        const std::string npcName = actor->GetDisplayFullName();
        const std::string playerName = GetPlayerName();
        const RE::DIALOGUE_DATA::Subtype subtype = topicInfo->parentTopic->data.subtype.get();
        if (subtype == RE::DIALOGUE_DATA::Subtype::kPickpocketNPC || subtype == RE::DIALOGUE_DATA::Subtype::kPickpocketCombat)
        {
            MantellaPapyrusInterface::AddMantellaEvent(npcName + " caught " + playerName + " trying to pick their pocket.");
            logger::info("{} caught the player picking their pocket", npcName);
        }

        if (IsEnabled() == false)
        {
            return;
        }
        // An answer to a topic the player picked is reported together with that topic (see ShowSubtitle)
        RE::UI* ui = RE::UI::GetSingleton();
        if (ui != nullptr && ui->IsMenuOpen(RE::DialogueMenu::MENU_NAME) == true)
        {
            return;
        }
        std::string line;
        RE::DialogueItem item = topicInfo->GetDialogueData(actor);
        for (RE::DialogueResponse* response : item.responses)
        {
            if (response != nullptr && response->text.empty() == false)
            {
                line += (line.empty() ? "" : " ") + std::string(response->text.c_str());
            }
        }
        if (line.empty() == true)
        {
            return;
        }
        std::string reason;
        if (subtype == RE::DIALOGUE_DATA::Subtype::kPickpocketTopic)
        {
            reason = " (a warning to " + playerName + ", who is crouched close to them as if to pick their pocket)";
        }
        MantellaPapyrusInterface::AddMantellaEvent(npcName + " said aloud" + reason + ": \"" + line + "\"");
        logger::info("({}) said on their own: {}", npcName, line);
    }
};

} // namespace Hooks

#pragma region Serialization
// -----------------------------------------------------------------------------
// JSON Serialization and Deserialization Functions
// -----------------------------------------------------------------------------
namespace
{
constexpr size_t MAX_DIALOGUE_LINES = 20000;
} // namespace

std::string SerializeDialogueHistoryToJSON()
{
    size_t totalDialogueLines = 0;
    for (const auto& [formID, dialogueLines] : Hooks::MantellaDialogueTracker::s_dialogueHistory)
    {
        totalDialogueLines += dialogueLines.size();
        if (totalDialogueLines > MAX_DIALOGUE_LINES)
        {
            // Exceeded threshold: Discard all saved dialogue history, to avoid savegame bloat. The threshold is so high (~6MB of data)
            // that this should never happen, but just to be safe.
            logger::warn("!!! Exceeded max dialogue lines threshold: Discarding all saved dialogue history.");
            return "{}";
        }
    }

    json j;
    for (const auto& [formID, dialogueLines] : Hooks::MantellaDialogueTracker::s_dialogueHistory)
    {
        j[std::to_string(formID)] = dialogueLines;
    }
    return j.dump();
}

bool DeserializeDialogueHistoryFromJSON(const std::string& jsonString)
{
    try
    {
        json j = json::parse(jsonString);
        Hooks::MantellaDialogueTracker::s_dialogueHistory.clear();
        for (auto it = j.begin(); it != j.end(); ++it)
        {
            RE::FormID formID = static_cast<RE::FormID>(std::stoul(it.key()));
            std::vector<Hooks::DialogueLine> dialogueLines = it.value().get<std::vector<Hooks::DialogueLine>>();
            Hooks::MantellaDialogueTracker::s_dialogueHistory.emplace(formID, std::move(dialogueLines));
        }
        logger::debug("Loaded {} actors with pending lines", Hooks::MantellaDialogueTracker::s_dialogueHistory.size());
        logger::info("Deserialized dialogue history with %zu entries.",
                     Hooks::MantellaDialogueTracker::s_dialogueHistory.size());
        return true;
    }
    catch (const json::parse_error& e)
    {
        logger::error("!!! Failed to parse dialogue history JSON: %s", e.what());
        return false;
    }
    catch (const std::exception& e)
    {
        logger::error("!!! Exception during deserialization: %s", e.what());
        return false;
    }
}

namespace
{
constexpr std::uint32_t SERIALIZATION_ID = 'MTDL';
constexpr std::uint32_t HISTORY_RECORD_TYPE = 'HIST';
constexpr std::uint32_t HISTORY_RECORD_VERSION = 1;
} // namespace

void MySaveCallback(SKSE::SerializationInterface* a_intfc)
{
    try
    {
        std::string jsonString = SerializeDialogueHistoryToJSON();
        if (a_intfc->OpenRecord(HISTORY_RECORD_TYPE, HISTORY_RECORD_VERSION) == false)
        {
            logger::error("!!! MySaveCallback: Failed to open 'HIST' record for serialization.");
            return;
        }
        std::uint32_t jsonLength = static_cast<std::uint32_t>(jsonString.size());
        if (a_intfc->WriteRecordData(&jsonLength, sizeof(jsonLength)) == false)
        {
            logger::error("!!! MySaveCallback: Failed to write JSON string length.");
            return;
        }
        if (a_intfc->WriteRecordData(jsonString.c_str(), jsonLength) == false)
        {
            logger::error("!!! MySaveCallback: Failed to write JSON string data.");
            return;
        }
        logger::info("MySaveCallback: Serialized dialogue history to SKSE co-save.");
    }
    catch (const std::exception& e)
    {
        logger::error(" !!! MySaveCallback: Exception during serialization: %s", e.what());
    }
}

void MyLoadCallback(SKSE::SerializationInterface* a_intfc)
{
    try
    {
        std::uint32_t type, version, length;
        while (a_intfc->GetNextRecordInfo(type, version, length))
        {
            if (type != HISTORY_RECORD_TYPE)
            {
                continue;
            }
            std::uint32_t jsonLength = 0;
            if (a_intfc->ReadRecordData(&jsonLength, sizeof(jsonLength)) != sizeof(jsonLength))
            {
                logger::error("!!! MyLoadCallback: Failed to read JSON string length.");
                continue;
            }
            std::string jsonString(jsonLength, '\0');
            if (a_intfc->ReadRecordData(&jsonString[0], jsonLength) != jsonLength)
            {
                logger::error("!!! MyLoadCallback: Failed to read JSON string data.");
                continue;
            }
            if (DeserializeDialogueHistoryFromJSON(jsonString))
            {
                logger::info("MyLoadCallback: Successfully loaded dialogue history from SKSE co-save.");
            }
            else
            {
                logger::error("!!! MyLoadCallback: Failed to deserialize dialogue history from JSON.");
            }
        }
    }
    catch (const std::exception& e)
    {
        logger::error("!!! MyLoadCallback: Exception during deserialization: %s", e.what());
    }
}

void MyRevertCallback(SKSE::SerializationInterface*)
{
    Hooks::MantellaDialogueTracker::s_dialogueHistory.clear();
    logger::info("MyRevertCallback: Cleared dialogue history.");
}
#pragma endregion

// -----------------------------------------------------------------------------
// SKSE Messaging Interface Listener
// -----------------------------------------------------------------------------

void OnSKSEMessage(SKSE::MessagingInterface::Message* a_msg)
{
    if (a_msg->type == SKSE::MessagingInterface::kDataLoaded)
    {
        Hooks::MantellaDialogueTracker::Setup();
        Hooks::SpokenLineSink::Install();
    }
    if (a_msg->type == SKSE::MessagingInterface::kPostLoad)
    {
        const SKSE::SerializationInterface* serialization = SKSE::GetSerializationInterface();
        if (serialization == nullptr)
        {
            logger::error("!!! OnSKSEMessage: Failed to get SKSE Serialization Interface.");
            return;
        }

        try
        {
            serialization->SetUniqueID(SERIALIZATION_ID);
            serialization->SetSaveCallback(MySaveCallback);
            serialization->SetLoadCallback(MyLoadCallback);
            serialization->SetRevertCallback(MyRevertCallback);
        }
        catch (const std::exception& e)
        {
            logger::error("!!! OnSKSEMessage: Exception during SKSE Serialization callbacks: %s", e.what());
        }

        logger::info("OnSKSEMessage: Registered SKSE Serialization callbacks for dialogue history.");
    }
}

void notifyConversationStart(RE::StaticFunctionTag*)
{
    logger::info("Conversation Started");
    if (Hooks::IsEnabled() == false)
    {
        return;
    }
    Hooks::MantellaDialogueTracker::OnConversationStarted();
}

void notifyActorAdded(RE::StaticFunctionTag*, std::vector<RE::TESForm*> actors)
{
    // call OnNewParticipant() for each actor
    for (RE::TESForm* actor : actors)
    {
        RE::Actor* actorForm = skyrim_cast<RE::Actor*>(actor);
        if (actorForm == nullptr)
        {
            logger::error("!!! notifyActorAdded: Actor is not an Actor form!");
            continue;
        }
        Hooks::MantellaDialogueTracker::OnNewParticipant(actorForm);
    }
}

void notifyActorRemoved(RE::StaticFunctionTag*, std::vector<RE::TESForm*> actors)
{
    logger::debug("Actor left conversation");
}

void notifyConversationEnd(RE::StaticFunctionTag*)
{
    logger::info("Conversation Ended");
    if (Hooks::IsEnabled() == false)
    {
        return;
    }
    Hooks::MantellaDialogueTracker::s_lastParticipants.clear();
}

bool Bind(RE::BSScript::IVirtualMachine* vm)
{
    std::string classname = "MantellaVanillaDialogue";
    vm->RegisterFunction("notifyConversationStart", classname, notifyConversationStart);
    vm->RegisterFunction("notifyNpcAdded", classname, notifyActorAdded);
    vm->RegisterFunction("notifyNpcRemoved", classname, notifyActorRemoved);
    vm->RegisterFunction("notifyConversationEnd", classname, notifyConversationEnd);
    return true;
}

SKSEPluginLoad(const SKSE::LoadInterface* skse)
{
    SKSE::Init(skse);
    SKSE::GetPapyrusInterface()->Register(Bind);
    SetupLog();
    MantellaDialogueIniConfig::loadConfiguration();
    const SKSE::MessagingInterface* messaging = SKSE::GetMessagingInterface();
    if (messaging != nullptr)
    {
        messaging->RegisterListener("SKSE", OnSKSEMessage);
        logger::info("SKSEPluginLoad: Registered SKSE messaging listener.");
    }
    else
    {
        logger::error("!!! SKSEPluginLoad: Failed to get SKSE Messaging Interface!");
    }
    Hooks::ShowSubtitle::Install();
    logger::info("SKSEPluginLoad: Installed ShowSubtitle hook.");
    return true;
}
