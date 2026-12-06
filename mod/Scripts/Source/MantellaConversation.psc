Scriptname MantellaConversation extends Quest hidden

Import SKSE_HTTP
Import Utility

Topic property MantellaDialogueLine1 auto
Topic property MantellaDialogueLine2 auto
MantellaRepository property repository auto
MantellaConstants property mConsts auto
Faction Property MantellaConversationParticipantsFaction Auto
FormList Property Participants auto
Quest Property MantellaConversationParticipantsQuest auto
SPELL Property MantellaIsTalkingSpell Auto
MantellaEquipmentDescriber Property EquipmentDescriber auto
Actor Property PlayerRef Auto
VoiceType Property MantellaVoice00  Auto  
MantellaInterface property EventInterface Auto
ReferenceAlias Property Narrator Auto
MantellaListenerScript Property Listener Auto
GlobalVariable Property GameDaysPassed Auto

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;           Globals           ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

String[] _ingameEvents
String[] _extraRequestActions
int[] _actorHandles = None
bool _actorsUpdated = false
int _contextHandle = 0
bool _does_accept_player_input = false
bool _isTalking = false
bool _hasBeenStopped = true
Actor _lastNpcToSpeak = None
string _lastSpeakerName = ""
string _repeatingMessage = ""
string _location = ""
int _initialTime = 0
bool _useNarrator = False
int _lastTopicInfo = 0
float httpReceivedTime = 0.0
string lineToSpeakError = "Error: No line transmitted for actor to speak"
bool microphoneEnabledLastKnownStatus = false
Actor[] _cachedNearbyActors = None
bool _awaitingPushToTalk = false
string _endReason = "" ; why the conversation is about to end, if it is not the usual way (see SetEndReason)
bool _waitingForActionResponse = true
int _actionResponseTimeout = 0
bool _playerInputPending = false
; The player ended the conversation from the game, and Mantella still has to be asked for the NPC's goodbye
bool _sayGoodbyePending = false
bool _sayGoodbyeRequested = false

event OnInit()
    RegisterForConversationEvents()
EndEvent

event OnPlayerLoadGame()
    RegisterForConversationEvents()
endEvent

Function RegisterForConversationEvents()
    RegisterForModEvent("SKSE_HTTP_OnHttpReplyReceived","OnHttpReplyReceived")
    RegisterForModEvent("SKSE_HTTP_OnHttpErrorReceived","OnHttpErrorReceived")
    RegisterForModEvent(EventInterface.EVENT_ACTIONS_PREFIX + mConsts.ACTION_RELOADCONVERSATION,"OnReloadConversationActionReceived")
    RegisterForModEvent(EventInterface.EVENT_ACTIONS_PREFIX + mConsts.ACTION_ENDCONVERSATION,"OnEndConversationActionReceived")
    RegisterForModEvent(EventInterface.EVENT_ACTIONS_PREFIX + mConsts.ACTION_REMOVECHARACTER,"OnRemoveCharacterActionReceived")
    RegisterForModEvent(EventInterface.EVENT_ADD_EVENT,"OnAddEventReceived")
    RegisterForModEvent(EventInterface.EVENT_ACTION_RESPONSE_COMPLETED,"OnActionResponseCompleted")
    RegisterForModEvent(EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + mConsts.ACTION_NPC_TELLNAME, "OnTellNameActionReceived")
    RegisterForModEvent(EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + mConsts.ACTION_NPC_PERMITTAKING, "OnPermitTakingActionReceived")
    RegisterForModEvent(EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + mConsts.ACTION_NPC_REPORTTHEFT, "OnReportTheftActionReceived")
    ; Follow is carried out by MantellaAdvancedAction_Follow. This only notes where the NPC is going with the player
    RegisterForModEvent(EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + mConsts.ACTION_NPC_FOLLOW, "OnFollowWithDestinationReceived")
EndFunction

; Opens the NPC's inventory to the player, and tells the NPC afterwards what the player took (with what it is worth, and whether it
; is precious to them), so that they can mind it. Utility.Wait only passes outside of menus: it returns once the inventory is closed
Function OpenInventoryToPlayer(Actor owner)
    if !owner
        return
    endIf
    SKSE_HTTP.RememberInventory(owner)
    owner.OpenInventory(true)
    Utility.Wait(0.1)
    string[] taken = SKSE_HTTP.GetTakenItems(owner)
    if taken.Length > 0
        string takenText = taken[0]
        int i = 1
        while i < taken.Length
            takenText += ", " + taken[i]
            i += 1
        endWhile
        AddIngameEvent(PlayerRef.GetDisplayName() + " took from " + owner.GetDisplayName() + "'s belongings: " + takenText + ".")
    endIf
EndFunction

; An NPC reports what the player took from their inventory as theft
event OnReportTheftActionReceived(Form speaker, Form conversationQuest, int argumentsHandle)
    string[] sourceNames = SKSE_HTTP.getStringArray(argumentsHandle, mConsts.ACTION_ARG_SOURCE)
    Actor victim = None
    if sourceNames.Length > 0
        victim = GetActorByName(sourceNames[0])
    endIf
    if !victim
        victim = speaker as Actor
    endIf
    if victim
        int value = SKSE_HTTP.ReportTheft(victim)
        if value > 0
            Debug.Notification(victim.GetDisplayName() + " reported you for theft.")
        else
            AddIngameEvent("There was nothing taken from " + victim.GetDisplayName() + " that could be reported as theft.")
        endIf
    endIf
endEvent

; An NPC without a name of their own told the player their name: from now on the game shows them by it
event OnTellNameActionReceived(Form speaker, Form conversationQuest, int argumentsHandle)
    string newName = SKSE_HTTP.getString(argumentsHandle, "name", "")
    if newName == ""
        return
    endIf
    string[] sourceNames = SKSE_HTTP.getStringArray(argumentsHandle, mConsts.ACTION_ARG_SOURCE)
    Actor npc = None
    if sourceNames.Length > 0
        npc = GetActorByName(sourceNames[0])
    endIf
    if !npc
        npc = speaker as Actor
    endIf
    if npc && npc != PlayerRef && !npc.GetLeveledActorBase().IsUnique()
        npc.SetDisplayName(newName, true)
    endIf
endEvent

; An NPC lets the player take some of their belongings lying or hanging around them
event OnPermitTakingActionReceived(Form speaker, Form conversationQuest, int argumentsHandle)
    string[] itemNames = SKSE_HTTP.getStringArray(argumentsHandle, "items")
    if itemNames.Length == 0
        return
    endIf
    string[] sourceNames = SKSE_HTTP.getStringArray(argumentsHandle, mConsts.ACTION_ARG_SOURCE)
    Actor owner = None
    if sourceNames.Length > 0
        owner = GetActorByName(sourceNames[0])
    endIf
    if !owner
        owner = speaker as Actor
    endIf
    if owner
        ; how many of each the player may take. 0: all of it
        int amount = SKSE_HTTP.getInt(argumentsHandle, "amount", 0)
        int allowed = SKSE_HTTP.AllowTakingOwnedItems(owner, itemNames, repository.objectNoticeDistance, amount)
        if allowed > 0
            Debug.Notification(owner.GetDisplayName() + " lets you take some of their things.")
        endIf
    endIf
endEvent

event OnFollowWithDestinationReceived(Form speaker, Form conversationQuest, int argumentsHandle)
    string destination = SKSE_HTTP.getString(argumentsHandle, "destination", "")
    if destination == ""
        return
    endIf
    string[] sourceNames = SKSE_HTTP.getStringArray(argumentsHandle, mConsts.ACTION_ARG_SOURCE)
    int i = 0
    while i < sourceNames.Length
        Actor companion = GetActorByName(sourceNames[i])
        if companion
            repository.SetCompanionDestination(companion, destination)
        endIf
        i += 1
    endWhile
endEvent

event OnUpdate()
    If (_repeatingMessage != "")
        Debug.Notification(_repeatingMessage)
        RegisterForSingleUpdate(10)
    EndIf
endEvent

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;    Start new conversation   ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

; Marks the next conversation as started by the player speaking to an NPC (free-flow talk key).
; Called before the conversation quest is started, which resets this script's variables: so it is kept in the repository
Function SetPlayerSpeaksFirst(bool playerSpeaksFirst)
    if playerSpeaksFirst
        repository.playerSpeaksFirstRequestTime = Utility.GetCurrentRealTime()
    else
        repository.playerSpeaksFirstRequestTime = 0.0
    endIf
EndFunction

; Whether the conversation being started was started with the free-flow talk key. Only a request of the last few seconds counts,
; so that one whose conversation never started does not apply to a later conversation
bool Function TakePlayerSpeaksFirstRequest()
    float requestTime = repository.playerSpeaksFirstRequestTime
    repository.playerSpeaksFirstRequestTime = 0.0
    return requestTime > 0.0 && Utility.GetCurrentRealTime() - requestTime < 10.0
EndFunction

function StartConversation(Actor[] actorsToStartConversationWith)
    int handle = SKSE_HTTP.createDictionary()
    SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE, mConsts.KEY_REQUESTTYPE_INIT)
    ; push-to-talk is set up in the game's mod menu, and Mantella listens for the key (also part of the start request below)
    SKSE_HTTP.setBool(handle, mConsts.KEY_PTT_ENABLED, repository.pushToTalkEnabled)
    SKSE_HTTP.setInt(handle, mConsts.KEY_PTT_KEYCODE, repository.MantellaPushToTalkHotkey)
    ; send request to initialize Mantella settings (set LLM connection, start up TTS service, load character_df etc) 
    ; while waiting for actor info and context to be prepared below
    SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
    
    AddActors(actorsToStartConversationWith)

    ; Counted after adding: animals are left out, so a conversation with only an animal does not start
    if(actorsToStartConversationWith.Length < 2 || Participants.GetSize() < 2)
        Debug.Notification("Not enough characters to start a conversation.")
        CleanupConversation()
        return
    endIf
    
    SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE, mConsts.KEY_REQUESTTYPE_STARTCONVERSATION)
    SKSE_HTTP.setString(handle, mConsts.KEY_STARTCONVERSATION_WORLDID, PlayerRef.GetDisplayName() + repository.worldID)
    SKSE_HTTP.setInt(handle, mConsts.KEY_PLAYSESSION, repository.playSessionId)
    if TakePlayerSpeaksFirstRequest()
        ; Free-flow: the player is already talking, so the NPC does not open with a greeting
        SKSE_HTTP.setBool(handle, "mantella_player_speaks_first", true)
    endIf
    BuildContext(true)
    AddCurrentActorsAndContext(handle, true)

    if repository.microphoneEnabled
        if repository.useHotkeyToStartMic
            SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_PTT)
        else
            SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_MIC)
        endIf
    Else
        SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_TEXT)
    endIf
    microphoneEnabledLastKnownStatus = repository.microphoneEnabled

    SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
    ; string address = "http://localhost:" + mConsts.HTTP_PORT + "/" + mConsts.HTTP_ROUTE_MAIN
    ; Debug.Notification("Sent StartConversation http request to " + address)
    int eventHandle = ModEvent.Create(EventInterface.EVENT_CONVERSATION_STARTED)
    if (eventHandle)        
        ModEvent.Send(eventHandle)
    endIf 
    MantellaVanillaDialogue.notifyConversationStart()
endFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;    Continue conversation    ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

Function AddActorsToConversation(Actor[] actorsToAdd)
    AddActors(actorsToAdd)    
EndFunction

Function RemoveActorsFromConversation(Actor[] actorsToRemove)
    RemoveActors(actorsToRemove)  
EndFunction

; Removes actors because the player chose to (dialogue option or spell).
; If that leaves nobody to talk to, the NPC says goodbye out loud before the conversation ends
Function DismissActorsFromConversation(Actor[] actorsToRemove)
    int remaining = Participants.GetSize()
    int i = 0
    While (i < actorsToRemove.Length)
        If (actorsToRemove[i] && Participants.HasForm(actorsToRemove[i]))
            remaining -= 1
        EndIf
        i += 1
    EndWhile
    If (remaining < Participants.GetSize() && remaining < 2 && IsPlayerInConversation() && !_hasBeenStopped)
        RequestGoodbye()
    Else
        RemoveActors(actorsToRemove)
    EndIf
EndFunction

Function RequestGoodbye()
    If (_sayGoodbyeRequested)
        ; Asked a second time: end right away instead of waiting for the goodbye
        EndConversation()
        return
    EndIf
    _sayGoodbyeRequested = true
    _sayGoodbyePending = true
    If (_does_accept_player_input)
        ; Nothing is on its way to Mantella while the game waits for the player, so ask now
        _does_accept_player_input = false
        ClearRepeatingMessage()
        RequestContinueConversation()
    EndIf
    ; Otherwise the request goes out with the next message to Mantella
EndFunction

Function SetIsTalking(bool isTalking)
    _isTalking = isTalking
EndFunction

bool Function GetIsTalking()
    return _isTalking
EndFunction

int Function GetNextTopicID()
    If (_lastTopicInfo == 0 || _lastTopicInfo == 2)
        return 1
    Else
        return 2
    EndIf
EndFunction

Topic Function GetTopicToUse(int transmittedID)
    If (transmittedID == 2)
        return MantellaDialogueLine2
    Else
        return MantellaDialogueLine1
    EndIf
EndFunction

event OnHttpReplyReceived(int typedDictionaryHandle)
    ; httpReceivedTime = Utility.GetCurrentRealTime()
    ; NOTE: When testing run times, remember to factor in the time it takes to trace a message (noted below) and subtract this number to get the "true" operation run time
    ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to trace a message", 2)
    string replyType = SKSE_HTTP.getString(typedDictionaryHandle, mConsts.KEY_REPLYTYPE ,"error")
    ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to determine reply type", 2)
    IF replyType == mConsts.KEY_REPLYTTYPE_INITCOMPLETED
        None
    ElseIf (replyType != "error")
        ContinueConversation(replyType, typedDictionaryHandle)        
    Else
        string errorMessage = SKSE_HTTP.getString(typedDictionaryHandle, "mantella_message","Error: Received an error reply from MantellaSoftware but there was no error message attached.")
        Debug.Notification(errorMessage)
        CleanupConversation()
    EndIf
endEvent

function ContinueConversation(string nextAction, int handle)
    ; Debug.Notification(nextAction)
    _awaitingPushToTalk = false
    if(nextAction == mConsts.KEY_REPLYTTYPE_STARTCONVERSATIONCOMPLETED)
        _hasBeenStopped = false
        _sayGoodbyePending = false
        _sayGoodbyeRequested = false
        ; With game screenshots enabled in Mantella, the game takes a screenshot for every response and reports each one
        SKSE_HTTP.SetScreenshotMessageVisible(repository.showScreenshotMessages)
        if(SKSE_HTTP.hasKey(handle,mConsts.KEY_STARTCONVERSATION_USENARRATOR))
            _useNarrator = SKSE_HTTP.getBool(handle, mConsts.KEY_STARTCONVERSATION_USENARRATOR, false)
        endif
        ;Debug.Notification("Conversation started.")
        RequestContinueConversation()
    elseIf(nextAction == mConsts.KEY_REPLYTYPE_NPCTALK)
        ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to realize NPC needs to respond", 2)
        If (_playerInputPending)
            ; A new response is starting after player input: make sure nothing from the previous response is still playing
            _playerInputPending = false
            StopCurrentVoiceline()
        EndIf
        int npcTalkHandle = SKSE_HTTP.getNestedDictionary(handle, mConsts.KEY_REPLYTYPE_NPCTALK)
        ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to get NPC talk handle", 2)
        ProcessNpcSpeak(npcTalkHandle)
        RequestContinueConversation()
    elseIf(_sayGoodbyePending && (nextAction == mConsts.KEY_REPLYTYPE_PLAYERTALK || nextAction == mConsts.KEY_REQUESTTYPE_TTS || nextAction == mConsts.KEY_REPLYTYPE_INTERRUPTED))
        ; The player ended the conversation in the meantime: ask for the goodbye instead of more input
        ClearRepeatingMessage()
        RequestContinueConversation()
    elseIf(nextAction == mConsts.KEY_REPLYTYPE_PLAYERTALK)
        _does_accept_player_input = True
        If (repository.microphoneEnabled && !repository.useHotkeyToStartMic)
            sendRequestForVoiceTranscribe()
        Else
            ShowRepeatingMessage("Awaiting player input...")
        EndIf
    elseIf (nextAction == mConsts.KEY_REQUESTTYPE_TTS)
        ClearRepeatingMessage()
        string transcribe = SKSE_HTTP.getString(handle, mConsts.KEY_TRANSCRIBE, "*Complete gibberish*")
        sendRequestForPlayerInput(transcribe, updateContext=True)
    elseIf (nextAction == mConsts.KEY_REPLYTYPE_INTERRUPTED)
        ; The player talked over the current line: follow up with a player input request.
        ; The current voiceline is not stopped here. Instead, it is cut just before the new response 
        ; starts to minimize the silence gap (and latency perception) between the old and new voiceline.
        ClearRepeatingMessage()
        ; With push-to-talk the interruption is deliberate (a key press, not noise picked up by an open mic),
        ; in which case Mantella asks for the NPC to stop talking right away
        If (SKSE_HTTP.getBool(handle, "mantella_stop_voiceline", false))
            StopCurrentVoiceline()
        EndIf
        ; The context is rebuilt: sending the previous one again would repeat in-game events Mantella has already been told about
        sendRequestForPlayerInput("", updateContext=True)
        ShowListeningMessage()
    elseIf(nextAction == mConsts.KEY_REPLYTYPE_NPCACTION)
        int npcActionHandle = SKSE_HTTP.getNestedDictionary(handle, mConsts.KEY_REPLYTYPE_NPCACTION)
        ProcessNpcAction(npcActionHandle)
        bool updateInGameEvents = SKSE_HTTP.getBool(npcActionHandle, mConsts.ACTION_REQUIRES_RESPONSE, false)
        RequestContinueConversation(updateInGameEvents=updateInGameEvents)
    elseIf(nextAction == mConsts.KEY_REPLYTYPE_ENDCONVERSATION)
        CleanupConversation()
    endIf
endFunction

function RequestContinueConversation(bool updateInGameEvents = false)
    if(!_hasBeenStopped)    
        int handle = SKSE_HTTP.createDictionary()
        SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE, mConsts.KEY_REQUESTTYPE_CONTINUECONVERSATION)

        ; _lastTopicInfo is only updated once a voiceline actually plays (see ProcessNpcSpeak)
        ; If this request does not result in a voiceline (eg the reply is "playertalk"),
        ; the same topic ID is re-sent on the next request instead of being skipped,
        ; keeping the alternation in sync with what was last heard in-game
        SKSE_HTTP.setInt(handle, mConsts.KEY_CONTINUECONVERSATION_TOPICINFOFILE, GetNextTopicID())

        if _sayGoodbyePending
            _sayGoodbyePending = false
            SKSE_HTTP.setBool(handle, "mantella_say_goodbye", true)
        endIf

        if(_extraRequestActions && _extraRequestActions.Length > 0)
            ;Debug.Notification("_extraRequestActions contains items. Sending them along with continue!")
            SKSE_HTTP.setStringArray(handle, mConsts.KEY_REQUEST_EXTRA_ACTIONS, _extraRequestActions)
            ClearExtraRequestAction()
            ;Debug.Notification("_extraRequestActions got cleared. Remaining items: " + _extraRequestActions.Length)
        endif

        if updateInGameEvents
            _contextHandle = SKSE_HTTP.createDictionary()
            
            ; Wait for action to complete with timeout
            _actionResponseTimeout = 0
            while _waitingForActionResponse && _actionResponseTimeout < 50
                Utility.Wait(0.1)
                _actionResponseTimeout += 1
            endWhile

            _waitingForActionResponse = true ; Reset for next action
            
            string[] past_events = deepcopy(_ingameEvents)
            SKSE_HTTP.setStringArray(_contextHandle, mConsts.KEY_CONTEXT_INGAMEEVENTS, past_events)
            ClearIngameEvent()
            SKSE_HTTP.setNestedDictionary(handle, mConsts.KEY_CONTEXT, _contextHandle)
        endIf

        if _actorsUpdated
            SKSE_HTTP.setNestedDictionariesArray(handle, mConsts.KEY_ACTORS, _actorHandles)
            _actorsUpdated = false
        endIf

        if repository.microphoneEnabled != microphoneEnabledLastKnownStatus
            if repository.microphoneEnabled
                if repository.useHotkeyToStartMic
                    SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_PTT)
                else
                    SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_MIC)
                endIf
            Else
                SKSE_HTTP.setString(handle, mConsts.KEY_INPUTTYPE, mConsts.KEY_INPUTTYPE_TEXT)
            endIf
            microphoneEnabledLastKnownStatus = repository.microphoneEnabled
        endIf

        SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
    EndIf
endFunction

function ProcessNpcSpeak(int handle)
    string speakerName = SKSE_HTTP.getString(handle, mConsts.KEY_ACTOR_SPEAKER, "Error: No speaker transmitted for action 'NPC talk'")
    ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to get speaker name", 2)
    ;Debug.Notification("Transmitted speaker name: "+ speakerName)
    Actor speaker = None
    bool isNarration = False
    float lineDuration = 0
    if _useNarrator
        isNarration = SKSE_HTTP.getBool(handle, mConsts.KEY_ACTOR_ISNARRATION, false)
    endIf
    if isNarration
        speaker = Narrator.GetReference() as Actor
        speakerName = "MantellaNarrator"
        lineDuration = SKSE_HTTP.getFloat(handle, mConsts.KEY_ACTOR_DURATION, 0)
        ;Debug.Notification("Using Narrator.")
    ; If actor is already loaded, do not load again from actors list
    elseif speakerName == _lastSpeakerName
        speaker = _lastNpcToSpeak
    else
        speaker = GetActorInConversation(speakerName)
    endIf
    
    ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " to get actor based on speaker name", 2)
    ;Debug.Notification("Chosen Actor: "+ speaker.GetDisplayName())

    if speaker != none
        WaitForNpcToFinishSpeaking(speaker, _lastNpcToSpeak)
        ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to wait for last NPC to finish speaking", 2)
        string lineToSpeak = SKSE_HTTP.getString(handle, mConsts.KEY_ACTOR_LINETOSPEAK, lineToSpeakError)
        ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to prepare response data", 2)
        int topicID = SKSE_HTTP.getInt(handle, mConsts.KEY_CONTINUECONVERSATION_TOPICINFOFILE, 1)

        if lineToSpeak != lineToSpeakError
            Topic topicToUse = GetTopicToUse(topicID)
            bool isPlayer = speaker == PlayerRef
            if isPlayer
                VoiceType orgRaceDefaultVoice = SKSE_HTTP.GetRaceDefaultVoiceType(speaker)
                SKSE_HTTP.SetRaceDefaultVoiceType(speaker,MantellaVoice00)

                NpcSpeak(speaker, lineToSpeak, topicToUse, false, lineDuration)
                SKSE_HTTP.SetRaceDefaultVoiceType(speaker,orgRaceDefaultVoice)
            else
                VoiceType orgVoice = SKSE_HTTP.GetVoiceType(speaker)
                ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to get orinal voice type", 2)
                SKSE_HTTP.SetVoiceType(speaker, MantellaVoice00)
                ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to set voice type", 2)

                NpcSpeak(speaker, lineToSpeak, topicToUse, isNarration, lineDuration)
                SKSE_HTTP.SetVoiceType(speaker, orgVoice)
            endif
            _lastNpcToSpeak = speaker
            _lastSpeakerName = speakerName
            ; Track the topic of the last voiceline actually played so that GetNextTopicID()
            ; always alternates relative to the last audible line
            ; Playing the same topic twice in a row can cause the engine to replay the
            ; previous (cached) voiceline instead of the newly written audio file
            _lastTopicInfo = topicID
        endIf
    endIf
    ; Get actions only after the NPC starts speaking to improve response times
    int[] actionsHandles = SKSE_HTTP.getNestedDictionariesArray(handle, mConsts.KEY_ACTOR_ACTIONS)
    if actionsHandles && actionsHandles.Length > 0
        RaiseActionEvent(speaker, actionsHandles)
    endIf
endFunction


function ProcessNpcAction(int handle)
    int[] actionsHandles = SKSE_HTTP.getNestedDictionariesArray(handle, mConsts.KEY_ACTOR_ACTIONS)
    if actionsHandles && actionsHandles.Length > 0
        RaiseActionEvent(None, actionsHandles)
    endIf
endFunction


function WaitForVoiceAssignment(Actor speaker, bool isPlayer)
    bool hasVoiceChanged = false
    float totalWaitTime = 0
    VoiceType currentVoice
    while hasVoiceChanged == false
        if isPlayer
            currentVoice = SKSE_HTTP.GetRaceDefaultVoiceType(speaker)
        else
            currentVoice = SKSE_HTTP.GetVoiceType(speaker)
        endIf

        if currentVoice == MantellaVoice00
            hasVoiceChanged = true
        elseIf totalWaitTime > 5
            Debug.Notification("Could not assign voiceline to NPC")
            hasVoiceChanged = true
        else
            Utility.Wait(0.01)
            totalWaitTime += 0.01
        endIf
    endWhile
endFunction

function NpcSpeak(Actor actorSpeaking, string lineToSay, Topic topicToUse, bool isSpokenByNarrator, float lineDuration)
    MantellaSubtitles.SetInjectTopicAndSubtitleForSpeaker(actorSpeaking, topicToUse, lineToSay)
    actorSpeaking.Say(topicToUse, abSpeakInPlayersHead=isSpokenByNarrator)
    ; Debug.Trace((Utility.GetCurrentRealTime() - httpReceivedTime) + " seconds to start speaking", 2)
    If (!isSpokenByNarrator)
        Actor NpcToLookAt = GetNpcToLookAt(actorSpeaking, _lastNpcToSpeak)
        if NpcToLookAt
            actorSpeaking.SetLookAt(NpcToLookAt)
            NpcToLookAt.SetLookAt(actorSpeaking)
        endIf
    Else
        ; Narrations do not have an actor to apply the IsTalking spell to, so a wait time needs to be forced here
        Utility.Wait(lineDuration)
    EndIf
    actorSpeaking.AddSpell(MantellaIsTalkingSpell, False)
endfunction

string function GetActorName(actor actorToGetName)
    string actorName = actorToGetName.GetDisplayName()
    int actorID = actorToGetName.GetFactionRank(MantellaConversationParticipantsFaction)
    if actorID > 0
        actorName = actorName + " " + actorID
    endIf
    return actorName
endFunction

Actor function GetActorInConversation(string actorName)
    int i = 0
    While i < Participants.GetSize()
        Actor currentActor = Participants.GetAt(i) as Actor
        if GetActorName(currentActor) == actorName
            return currentActor
        endIf
        i += 1
    EndWhile
    return none
endFunction

Actor function GetActorByName(string actorName)
    ; First, search conversation participants
    Actor currentActor = GetActorInConversation(actorName)
    if currentActor != None
        return currentActor
    endIf
    
    ; If not in conversation, search the most recent nearby actors cache
    if _cachedNearbyActors
        int i = 0
        While i < _cachedNearbyActors.Length
            Actor nearbyActor = _cachedNearbyActors[i]
            if nearbyActor != None
                ; Match by display name (nearby actors don't have numbered suffixes)
                if nearbyActor.GetDisplayName() == actorName
                    return nearbyActor
                endIf
            endIf
            i += 1
        EndWhile
        ; Someone whose own name the NPCs do not know is referred to by the game's name for them (eg "Fisherman")
        i = 0
        While i < _cachedNearbyActors.Length
            Actor namelessActor = _cachedNearbyActors[i]
            if namelessActor != None && namelessActor.GetLeveledActorBase() && namelessActor.GetLeveledActorBase().GetName() == actorName
                return namelessActor
            endIf
            i += 1
        EndWhile
    endIf
    
    ; Not found in conversation or nearby - return None
    return None
endFunction

Actor function GetFirstGuardActor()
    ; Check each NPC in the conversation to see if they are a guard, returning the first result
    int i = 0
    While i < Participants.GetSize()
        Actor currentActor = Participants.GetAt(i) as Actor
        if currentActor != None && currentActor.IsGuard()
            return currentActor
        endIf
        i += 1
    EndWhile
    return None
endFunction

Actor[] function GetCachedNearbyActors()
    ; Returns the most recent cached nearby actors (populated by BuildContext)
    return _cachedNearbyActors
endFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;       End conversation      ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

event OnEndConversationActionReceived(Form speaker)
    EndConversation()
endEvent

; Tells Mantella why the conversation ends, if it ends next (eg mConsts.ENDCONVERSATION_REASON_PLAYERLEFT). "" for none
Function SetEndReason(string reason)
    _endReason = reason
EndFunction

Function EndConversation()
    _hasBeenStopped = true
    int handle = SKSE_HTTP.createDictionary()
    SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE,mConsts.KEY_REQUESTTYPE_ENDCONVERSATION)
    if _endReason != ""
        SKSE_HTTP.setString(handle, mConsts.KEY_ENDCONVERSATION_REASON, _endReason)
        _endReason = ""
    endIf
    SKSE_HTTP.setInt(handle, mConsts.KEY_PLAYSESSION, repository.playSessionId)
    SKSE_HTTP.setFloat(handle, mConsts.KEY_ENDCONVERSATION_TIMESTAMP, GameDaysPassed.GetValue() + 1) ; +1 because days start at 0
    SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
EndFunction

Function CleanupConversation()
    ; A reply that is still on its way must not continue a conversation that has been cleaned up
    _hasBeenStopped = true
    int i = 0
    ; Asked before the participants are cleared: a conversation between NPCs ends quietly, unless its messages are enabled in the mod menu
    bool showEndMessage = IsPlayerInConversation() || repository.showNpcConversationMessages
    ClearParticipants()
    ClearRepeatingMessage()
    _awaitingPushToTalk = false
    SKSE_HTTP.SetScreenshotMessageVisible(true)
    _ingameEvents = None
    _does_accept_player_input = false
    _isTalking = false
    _lastNpcToSpeak = None
    _lastTopicInfo = 0
    _cachedNearbyActors = None
    _playerInputPending = false
    _sayGoodbyePending = false
    _sayGoodbyeRequested = false
    ;SKSE_HTTP.clearAllDictionaries()
    If (MantellaConversationParticipantsQuest.IsRunning())
        MantellaConversationParticipantsQuest.Stop()
    EndIf
    int handle = ModEvent.Create(EventInterface.EVENT_CONVERSATION_ENDED)
    if (handle)        
        ModEvent.Send(handle)
    endIf 
    MantellaVanillaDialogue.notifyConversationEnd()
    If (showEndMessage)
        Debug.Notification("Conversation ended.")
    EndIf
    Stop()
EndFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;      Remove character       ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

event OnRemoveCharacterActionReceived(Form speaker)
    Actor[] actors = new Actor[2]
    actors[0] = speaker as Actor
    RemoveActors(actors)
endEvent

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;   Handle player speaking    ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

function sendRequestForPlayerInput(string playerInput, bool updateContext)
    if(!_hasBeenStopped)
        _playerInputPending = true
        int handle = SKSE_HTTP.createDictionary()
        SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE, mConsts.KEY_REQUESTTYPE_PLAYERINPUT)
        SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE_PLAYERINPUT, playerinput)
        ; Send the topic to use in case the player's input is voiced
        ; (without this the server falls back to topic 1, which can break the topic alternation)
        SKSE_HTTP.setInt(handle, mConsts.KEY_CONTINUECONVERSATION_TOPICINFOFILE, GetNextTopicID())

        if repository.targetTrackingAngerState ; only the anger state of the NPCs is updated by UpdateNpcsInConversationArray()
            UpdateNpcsInConversationArray()
        endIf
        UpdateActivities()
        SKSE_HTTP.setNestedDictionariesArray(handle, mConsts.KEY_ACTORS, _actorHandles)

        if updateContext ; if context has not been refreshed recently
            BuildContext()
        endIf
        SKSE_HTTP.setNestedDictionary(handle, mConsts.KEY_CONTEXT, _contextHandle)

        SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
    EndIf
endFunction

function sendRequestForVoiceTranscribe()
    if(!_does_accept_player_input)
        return
    Else
        _does_accept_player_input = False
    endif

    sendRequestForPlayerInput("", updateContext=True)
    ShowListeningMessage()
endFunction

function GetPlayerTextInput()
    if(!_does_accept_player_input)
        return
    endif

    ; Sneak in context refresh before textbox opens
    ; As of writing, BuildContext() takes ~0.3 seconds to run,
    ; but if this runtime increases in the future the delay may become noticeable
    BuildContext()

    UIExtensions.InitMenu("UITextEntryMenu")
    UIExtensions.OpenMenu("UITextEntryMenu")

    string result = UIExtensions.GetMenuResultString("UITextEntryMenu")
    if (result && result != "")
        sendRequestForPlayerInput(result, updateContext=False)
        _does_accept_player_input = False
        ClearRepeatingMessage()
    endIf
endFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;     Handle NPC speaking     ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

Actor function GetNpcToLookAt(Actor speaker, Actor lastNpcToSpeak)
    Actor NpcToLookAt = None
    if (lastNpcToSpeak != speaker)
        if (lastNpcToSpeak != None)
            NpcToLookAt = lastNpcToSpeak
        else
            lastNpcToSpeak = speaker
            int i = 0
            while i < CountActorsInConversation()
                Actor tmpActor = GetActorInConversationByIndex(i)
                if GetActorName(tmpActor) != GetActorName(speaker)
                    NpcToLookAt = tmpActor
                endIf
                i += 1
            endWhile
            if IsPlayerInConversation()
                NpcToLookAt = PlayerRef
            endIf
        endIf
    elseIf IsPlayerInConversation()
        NpcToLookAt = PlayerRef
    endIf
    return NpcToLookAt
endFunction

function WaitForNpcToFinishSpeaking(Actor speaker, Actor lastNpcToSpeak)
    ; if this is the start of the conversation there is no need to wait, so skip this function entirely
    if lastNpcToSpeak != None
        ; if the current NPC did not speak last in a multi-NPC conversation, 
        ; wait for the last NPC to finish speaking to avoid interrupting
        ; and then cast the IsTalking spell on the current NPC (mainly to check that they are not speaking non-Mantella voicelines)
        if speaker != lastNpcToSpeak 
            WaitForSpecificNpcToFinishSpeaking(lastNpcToSpeak)
            speaker.AddSpell(MantellaIsTalkingSpell, False)
            Utility.Wait(0.01) ; allow time for _isTalking to be set
        endIf
        ; wait for the current NPC to finish speaking before starting the next voiceline
        WaitForSpecificNpcToFinishSpeaking(speaker)
    endIf
endFunction

Function StopCurrentVoiceline()
    If (_lastNpcToSpeak != None)
        SKSE_HTTP.StopVoiceLine(_lastNpcToSpeak)
        ; RemoveSpell fires OnEffectFinish -> SetIsTalking(false), 
        ; but is set here too so the clear is immediate
        _lastNpcToSpeak.RemoveSpell(MantellaIsTalkingSpell)
        _isTalking = false
    EndIf
EndFunction

function WaitForSpecificNpcToFinishSpeaking(Actor selectedNpc)
    float waitTime = 0.01
    float totalWaitTime = 0
    while _isTalking == true ; wait until the NPC has finished speaking
        Utility.Wait(waitTime)
        totalWaitTime += waitTime
        if totalWaitTime > 10 ; note that this isn't really in seconds due to the overhead of the loop running
            Debug.Notification("NPC speaking too long, ending wait...")
            _isTalking = false
        endIf
    endWhile
    selectedNpc.RemoveSpell(MantellaIsTalkingSpell)
endFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;       Action handler        ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

Function RaiseActionEvent(Actor speaker, int[] actionsHandles)
    ; Processes actions array, automatically detecting legacy vs advanced actions.
    ;
    ; Args:
    ;     speaker: The NPC who spoke (for context)
    ;     actionsHandles: Array of SKSE_HTTP dictionary handles, one per action
    ;
    ; Each action handle contains:
    ;     - "identifier": Action name (e.g., "mantella_npc_follow")
    ;     - "arguments" (optional): Dictionary with parameters
    ;       - If present = advanced action (sends to MantellaConversation_Advanced_Action_ prefix)
    ;       - If absent = legacy action (sends to MantellaConversation_Action_ prefix)
    ;
    ; Fallback Behavior:
    ;     If LLM forgets to include arguments for a built-in action, it will be routed
    ;     to the legacy handler, which will execute the action on the speaker only.
    
    if !actionsHandles || actionsHandles.Length == 0
        return ; dont send out an action event if there are no actions to act upon
    endIf
    
    int i = 0
    While i < actionsHandles.Length
        int actionHandle = actionsHandles[i]
        
        ; Extract action identifier
        string actionIdentifier = SKSE_HTTP.getString(actionHandle, mConsts.ACTION_IDENTIFIER, "")
        
        if actionIdentifier != ""
            ; Check for special handling (eg inventory action timing)
            if (actionIdentifier == mConsts.ACTION_NPC_INVENTORY) || (actionIdentifier == mConsts.ACTION_NPC_BARTER)
                Utility.Wait(0.5)
                WaitForNpcToFinishSpeaking(speaker, _lastNpcToSpeak)
            endIf
            
            if actionIdentifier == mConsts.KEY_REQUESTTYPE_ENDCONVERSATION
                EndConversation()
            else
                int argumentsHandle = SKSE_HTTP.getNestedDictionary(actionHandle, mConsts.ACTION_ARGUMENTS, 0)
                ; Detect if this is an advanced action (has arguments) or legacy action (no arguments)
                if argumentsHandle != 0
                    string eventName = EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + actionIdentifier
                    int eventHandle = ModEvent.Create(eventName)
                    if eventHandle
                        ModEvent.PushForm(eventHandle, _lastNpcToSpeak)
                        ModEvent.PushForm(eventHandle, Self as Quest)  ; For name resolution
                        ModEvent.PushInt(eventHandle, argumentsHandle)
                        ModEvent.Send(eventHandle)
                    else
                        Debug.Notification("Mantella: ERROR - Failed to create advanced action event handle")
                    endIf
                else
                    ; LEGACY ACTION PATH
                    if !(speaker)
                        if _lastNpcToSpeak
                            speaker = _lastNpcToSpeak
                        else
                            speaker = GetActorInConversationByIndex(1)
                        endIf
                    endIf
                    string eventName = EventInterface.EVENT_ACTIONS_PREFIX + actionIdentifier
                    ; Legacy action: no arguments, send with simple signature
                    ; This handles both:
                    ;   1. Player-created custom actions built when the old system was in place
                    ;   2. Built-in actions when LLM forgets arguments (fallback to speaker-only)
                    int eventHandle = ModEvent.Create(eventName)
                    if eventHandle
                        ModEvent.PushForm(eventHandle, speaker)
                        ModEvent.Send(eventHandle)
                    endIf
                endIf
            endIf
        else
            Debug.Trace("Mantella: Warning - Action missing identifier", 1)
        endIf
        
        i += 1
    EndWhile
EndFunction

Function AddExtraRequestAction(string extraAction)
    if(!_extraRequestActions)
        _extraRequestActions = Utility.CreateStringArray(1)
    Else
        _extraRequestActions = Utility.ResizeStringArray(_extraRequestActions, _extraRequestActions.Length + 1)
    endif
    _extraRequestActions[_extraRequestActions.Length - 1] = extraAction
EndFunction

Function ClearExtraRequestAction()
    _extraRequestActions = Utility.CreateStringArray(0)
EndFunction

Function SendActorAddedEvents(Form[] actorsAdded)
    int index = 0
    While (index < actorsAdded.Length)
        Actor speaker = actorsAdded[index] as Actor
        If (speaker)
            int handle = ModEvent.Create(EventInterface.EVENT_CONVERSATION_NPC_ADDED)
            if (handle)
                ModEvent.PushForm(handle, speaker)
                ModEvent.Send(handle)
            endIf 
        EndIf
        index += 1
    EndWhile
    MantellaVanillaDialogue.notifyNpcAdded(actorsAdded)
EndFunction

Function SendActorRemovedEvents(Form[] actorsRemoved)
    int index = 0
    While (index < actorsRemoved.Length)
        Actor speaker = actorsRemoved[index] as Actor
        int handle = ModEvent.Create(EventInterface.EVENT_CONVERSATION_NPC_REMOVED)
        if (handle)
            ModEvent.PushForm(handle, speaker)
            ModEvent.Send(handle)
        endIf 
        index += 1
    EndWhile
    MantellaVanillaDialogue.notifyNpcRemoved(actorsRemoved)
EndFunction

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;        Ingame events        ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

Function AddIngameEvent(string eventText)
    if (eventText != "")
        if(!_ingameEvents)
            _ingameEvents = Utility.CreateStringArray(1)
        Else
            _ingameEvents = Utility.ResizeStringArray(_ingameEvents, _ingameEvents.Length + 1)
        endif
        _ingameEvents[_ingameEvents.Length - 1] = eventText
    endIf
EndFunction

Function ClearIngameEvent()
    _ingameEvents = Utility.CreateStringArray(0)
EndFunction

event OnAddEventReceived(string text)
    AddIngameEvent(text)
endEvent

event OnActionResponseCompleted(string actionIdentifier)
    _waitingForActionResponse = false
endEvent

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
; Action: Reload conversation ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

event OnReloadConversationActionReceived(Form speaker)
    ; Debug.Notification("OnReloadConversationActionReceived triggered")
    AddExtraRequestAction(mConsts.ACTION_RELOADCONVERSATION)
endEvent

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;       Error handling        ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

event OnHttpErrorReceived(int typedDictionaryHandle)
    string errorMessage = SKSE_HTTP.getString(typedDictionaryHandle, mConsts.HTTP_ERROR ,"error")
    If (errorMessage != "error")
        Debug.Notification("Received SKSE_HTTP error: " + errorMessage)        
        CleanupConversation()
    Else
        Debug.Notification("Error: Received an error event from SKSE_HTTP but did not receive an error message.")
        CleanupConversation()
    EndIf
endEvent

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;            Access           ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;



;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;            Utils            ;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

bool Function IsActorInConversation(Actor actorToCheck)
    return actorToCheck != None && Participants.HasForm(actorToCheck)
EndFunction

bool Function IsPlayerInConversation()
    int i = 0
    While i < Participants.GetSize()
        if (Participants.GetAt(i) == PlayerRef)
            return true
        endif
        i += 1
    EndWhile
    return false    
EndFunction

Function CauseReassignmentOfParticipantAlias()
    If (MantellaConversationParticipantsQuest.IsRunning())
        ;Debug.Notification("Stopping MantellaConversationParticipantsQuest")
        MantellaConversationParticipantsQuest.Stop()
    EndIf
    ;Debug.Notification("Starting MantellaConversationParticipantsQuest to asign QuestAlias")
    MantellaConversationParticipantsQuest.Start()
EndFunction

; Whether a conversation can be held with the actor. Animals (horses, cows, dogs, chickens, skeevers, wolves, rabbits, ...) cannot talk,
; unlike people and intelligent creatures such as dragons. The game marks animals with the keyword ActorTypeAnimal
bool Function CanTalk(Actor target)
    if !target
        return false
    endIf
    if target == PlayerRef
        return true
    endIf
    Race targetRace = target.GetRace()
    ; Barbas is marked as an animal by the game, but he talks
    if targetRace == (Game.GetFormFromFile(0x000CD657, "Skyrim.esm") as Race)
        return true
    endIf
    ; Death hounds are not marked as animals by the game, but they are beasts
    if targetRace == (Game.GetFormFromFile(0x0000C5F0, "Dawnguard.esm") as Race) || targetRace == (Game.GetFormFromFile(0x00003D02, "Dawnguard.esm") as Race)
        return false
    endIf
    Keyword animalKeyword = Keyword.GetKeyword("ActorTypeAnimal")
    return !(animalKeyword && target.HasKeyword(animalKeyword))
EndFunction

Function AddActors(Actor[] actorsToAdd)
    int i = 0
    Form[] actorsAdded = Utility.CreateFormArray(0)
    While i < actorsToAdd.Length
        Actor possibleNewActor = actorsToAdd[i]
        int pos = Participants.Find(possibleNewActor)
        if(pos < 0 && CanTalk(possibleNewActor))
            Participants.AddForm(possibleNewActor)
            possibleNewActor.AddToFaction(MantellaConversationParticipantsFaction)
            actorsAdded = Utility.ResizeFormArray(actorsAdded, actorsAdded.Length + 1)
            actorsAdded[actorsAdded.Length - 1] = possibleNewActor

            ; check if there are multiple actors with the same name
            int nameCount = 0
            int j = 0
            bool break = false
            if (possibleNewActor != PlayerRef) ; ignore the player having the same name as an actor
                While (j < Participants.GetSize()) && (break==false)
                    Actor currentActor = Participants.GetAt(j) as Actor
                    if (currentActor.GetDisplayName() == possibleNewActor.GetDisplayName())
                        nameCount += 1
                        if (currentActor == possibleNewActor) ; stop counting when the exact actor is found (not just the same name)
                            break = true
                        endIf
                    endIf
                    j += 1
                EndWhile

                if (nameCount > 1)
                    ; set an ID to this non-uniquely-named actor in the form of a faction rank
                    ; these uniquely ID'd names can be called via the GetActorName() function
                    possibleNewActor.SetFactionRank(MantellaConversationParticipantsFaction, nameCount)
                endIf
            endIf
        endIf
        i += 1
    EndWhile
    If (actorsAdded.Length > 0)
        CauseReassignmentOfParticipantAlias()
        BuildNpcsInConversationArray()
        SendActorAddedEvents(actorsAdded)
    EndIf
    
    ;PrintActorsInConversation()
EndFunction

Function RemoveActors(Actor[] actorsToRemove)
    PrintActorsArray("Actors to remove: ",actorsToRemove)
    Form[] actorsRemoved = Utility.CreateFormArray(0)
    ; Asked before anyone is removed: in a conversation between NPCs the messages are only shown if they are enabled in the mod menu
    bool showLeftMessages = IsPlayerInConversation() || repository.showNpcConversationMessages
    int i = 0
    While (i < actorsToRemove.Length)
        Actor actorInQuestion = actorsToRemove[i]
        If (Participants.HasForm(actorInQuestion))
            actorsRemoved = Utility.ResizeFormArray(actorsRemoved, actorsRemoved.Length + 1)
            actorsRemoved[actorsRemoved.Length - 1] = actorInQuestion
            Participants.RemoveAddedForm(actorInQuestion)
            actorInQuestion.RemoveFromFaction(MantellaConversationParticipantsFaction)
            If (showLeftMessages)
                Debug.Notification(actorInQuestion.GetDisplayName()+" left the conversation.")
            EndIf
        EndIf
        i += 1
    EndWhile
    if (Participants.GetSize() < 2)
        EndConversation()
    ElseIf (actorsRemoved.Length > 0)
        CauseReassignmentOfParticipantAlias()
        BuildNpcsInConversationArray()
        SendActorRemovedEvents(actorsRemoved)
    endIf
    ;PrintActorsInConversation()
EndFunction

Function ClearParticipants()
    int i = 0
    While i < Participants.GetSize()
        (Participants.GetAt(i) as Actor).RemoveFromFaction(MantellaConversationParticipantsFaction)
        i += 1
    EndWhile
    Participants.Revert()
EndFunction

bool Function ContainsActor(Actor[] arrayToCheck, Actor actorCheckFor)
    int i = 0
    While i < arrayToCheck.Length
        If (arrayToCheck[i] == actorCheckFor)
            return True
        EndIf
        i += 1
    EndWhile
    return False
EndFunction

Function PrintActorsArray(string prefix, Actor[] actors)
    int i = 0
    string actor_message = ""
    While i < actors.Length
        actor_message += GetActorName(actors[i]) + ", "
        i += 1
    EndWhile
    ;Debug.Notification(prefix + actor_message)
EndFunction

Function PrintActorsInConversation()
    int i = 0
    string actor_message = ""
    While i < Participants.GetSize()
        actor_message += GetActorName(Participants.GetAt(i) as Actor) + ", "
        i += 1
    EndWhile
    Debug.Notification(actor_message)
EndFunction

int Function CountActorsInConversation()
    return Participants.GetSize()
EndFunction

Actor Function GetActorInConversationByIndex(int indexOfActor) 
    If (indexOfActor >= 0 && indexOfActor < Participants.getSize())
        return Participants.GetAt(indexOfActor) as Actor
    EndIf
    return none
EndFunction

Function AddCurrentActorsAndContext(int handleToAddTo, bool isConversationStart = false)
    ;Add Actors
    SKSE_HTTP.setNestedDictionariesArray(handleToAddTo, mConsts.KEY_ACTORS, _actorHandles)
    ;add context
    SKSE_HTTP.setNestedDictionary(handleToAddTo, mConsts.KEY_CONTEXT, _contextHandle)
EndFunction

int[] function BuildNpcsInConversationArray()
    _actorHandles =  Utility.CreateIntArray(Participants.GetSize())
    int i = 0
    While i < Participants.GetSize()
        _actorHandles[i] = buildActorSetting(Participants.GetAt(i) as Actor)
        i += 1
    EndWhile
    _actorsUpdated = true
endFunction

int[] function UpdateNpcsInConversationArray()
    ; Update NPC details where variables are dynamic
    int i = 0
    While i < Participants.GetSize()
        Actor actorToBuild = Participants.GetAt(i) as Actor
        SKSE_HTTP.setBool(_actorHandles[i], mConsts.KEY_ACTOR_ISINCOMBAT, actorToBuild.IsInCombat())
        i += 1
    EndWhile
endFunction

int function buildActorSetting(Actor actorToBuild)  
    int handle = SKSE_HTTP.createDictionary()
    SKSE_HTTP.setInt(handle, mConsts.KEY_ACTOR_BASEID, (actorToBuild.getactorbase() as form).getformid())
    SKSE_HTTP.setInt(handle, mConsts.KEY_ACTOR_REFID, (actorToBuild as form).getformid())
    SKSE_HTTP.setString(handle, mConsts.KEY_ACTOR_NAME, GetActorName(actorToBuild))
    bool isPlayerCharacter = actorToBuild == PlayerRef
    SKSE_HTTP.setBool(handle, mConsts.KEY_ACTOR_ISPLAYER, isPlayerCharacter)
    SKSE_HTTP.setInt(handle, mConsts.KEY_ACTOR_GENDER, actorToBuild.getleveledactorbase().getsex())
    SKSE_HTTP.setString(handle, mConsts.KEY_ACTOR_RACE, actorToBuild.getrace())
    SKSE_HTTP.setInt(handle, mConsts.KEY_ACTOR_RELATIONSHIPRANK, actorToBuild.getrelationshiprank(PlayerRef))
    SKSE_HTTP.setString(handle, mConsts.KEY_ACTOR_VOICETYPE, actorToBuild.GetVoiceType())
    SKSE_HTTP.setBool(handle, mConsts.KEY_ACTOR_ISINCOMBAT, actorToBuild.IsInCombat())
    SKSE_HTTP.setBool(handle, mConsts.KEY_ACTOR_ISENEMY, actorToBuild.getcombattarget() == PlayerRef)
    EquipmentDescriber.AddEquipmentDescription(handle, actorToBuild, isPlayerCharacter, repository)
    int customActorValuesHandle = SKSE_HTTP.createDictionary()
    If (isPlayerCharacter)
        AddCustomPCValues(customActorValuesHandle, actorToBuild)
    Else
        ; NPCs that are not unique ("Fisherman", "bandit") have no name of their own
        ActorBase leveledBase = actorToBuild.GetLeveledActorBase()
        if leveledBase
            SKSE_HTTP.setBool(customActorValuesHandle, mConsts.KEY_ACTOR_ISUNIQUE, leveledBase.IsUnique())
            ; the game's own name for them, also once they are shown under a name they gave themselves
            SKSE_HTTP.setString(customActorValuesHandle, mConsts.KEY_ACTOR_BASENAME, leveledBase.GetName())
        endIf
        If (repository.notableItemsEnabled)
            AddNotableItems(customActorValuesHandle, actorToBuild)
        EndIf
        If (repository.noticeObjectsEnabled)
            ; what is around them (a burning campfire, a tent, a forge, ...), so that they know about it
            string[] nearbyObjects = SKSE_HTTP.GetNearbyObjects(actorToBuild, repository.objectNoticeDistance, 8)
            SKSE_HTTP.setBool(customActorValuesHandle, mConsts.KEY_ACTOR_NEARBYOBJECTSCHECKED, true)
            if nearbyObjects.Length > 0
                SKSE_HTTP.setStringArray(customActorValuesHandle, mConsts.KEY_ACTOR_NEARBYOBJECTS, nearbyObjects)
            endIf
            ; what lies or hangs around them that is theirs (taking it would be stealing, unless they allow it)
            string[] ownedItems = SKSE_HTTP.GetOwnedItemsNearby(actorToBuild, repository.objectNoticeDistance, 8)
            if ownedItems.Length > 0
                SKSE_HTTP.setStringArray(customActorValuesHandle, mConsts.KEY_ACTOR_OWNEDITEMS, ownedItems)
            endIf
        EndIf
    EndIf
    ; what they are busy with (mining, chopping wood, sleeping, ...), so that they know it themselves
    SKSE_HTTP.setString(customActorValuesHandle, "mantella_actor_activity", GetActivity(actorToBuild))
    SKSE_HTTP.setNestedDictionary(handle, mConsts.KEY_ACTOR_CUSTOMVALUES, customActorValuesHandle)
    return handle
endFunction

; What an actor is busy with, worded to follow "<name> is currently ". "" if nothing in particular
string Function GetActivity(Actor target)
    if !target
        return ""
    endIf
    if target.IsOnMount()
        return "riding a mount"
    endIf
    if target.GetSleepState() >= 3
        return "asleep"
    endIf
    ObjectReference furnitureRef = target.GetFurnitureReference()
    if !furnitureRef
        return ""
    endIf
    Form furnitureBase = furnitureRef.GetBaseObject()
    if !furnitureBase
        return ""
    endIf
    if furnitureBase.HasKeywordString("isPickaxeFloor") || furnitureBase.HasKeywordString("isPickaxeWall") || furnitureBase.HasKeywordString("isPickaxeTable")
        return "mining with a pickaxe"
    elseIf furnitureBase.HasKeywordString("FurnitureWoodChoppingBlock")
        return "chopping wood"
    elseIf furnitureBase.HasKeywordString("FurnitureResourceObjectSawmill")
        return "working at a sawmill"
    elseIf furnitureBase.HasKeywordString("isGrainMill")
        return "working at a grain mill"
    elseIf furnitureBase.HasKeywordString("CraftingSmithingForge")
        return "working at a forge"
    elseIf furnitureBase.HasKeywordString("CraftingSmithingArmorTable")
        return "working at a workbench"
    elseIf furnitureBase.HasKeywordString("CraftingSmithingSharpeningWheel")
        return "sharpening a blade at a grindstone"
    elseIf furnitureBase.HasKeywordString("CraftingSmelter")
        return "working at a smelter"
    elseIf furnitureBase.HasKeywordString("CraftingTanningRack")
        return "working at a tanning rack"
    elseIf furnitureBase.HasKeywordString("CraftingCookpot")
        return "cooking"
    elseIf furnitureBase.HasKeywordString("isAlchemy")
        return "working at an alchemy lab"
    elseIf furnitureBase.HasKeywordString("isEnchanting")
        return "working at an arcane enchanter"
    elseIf furnitureBase.HasKeywordString("FurnitureBedRoll")
        return "lying in a bed"
    endIf
    string furnitureName = furnitureBase.GetName()
    if furnitureName != "" && furnitureName != "This should not be visible" ; the name of invisible furniture markers
        return "using the " + furnitureName
    endIf
    return ""
EndFunction

; Refreshes what each participant is busy with in the data that is sent to Mantella
Function UpdateActivities()
    int i = 0
    While i < Participants.GetSize() && i < _actorHandles.Length
        int customActorValuesHandle = SKSE_HTTP.getNestedDictionary(_actorHandles[i], mConsts.KEY_ACTOR_CUSTOMVALUES)
        if customActorValuesHandle
            SKSE_HTTP.setString(customActorValuesHandle, "mantella_actor_activity", GetActivity(Participants.GetAt(i) as Actor))
        endIf
        i += 1
    EndWhile
EndFunction

; The notable things an NPC carries, for them to possibly bring up in conversation: a lot of gold, notes and maps, keys,
; valuable items and books. What they wear and wield is left out, as that is described with their equipment
Function AddNotableItems(int customActorValuesHandle, Actor carrier)
    int minimumGold = 100
    int minimumItemValue = 100
    int maximumItems = 6
    string[] notableItems = SKSE_HTTP.GetNotableItems(carrier, minimumGold, minimumItemValue, maximumItems)
    if notableItems.Length > 0
        SKSE_HTTP.setStringArray(customActorValuesHandle, mConsts.KEY_ACTOR_NOTABLEITEMS, notableItems)
    endIf
    ; what else they have, so that an NPC with nothing to give does not offer anything
    string[] carriedKinds = SKSE_HTTP.GetCarriedItemKinds(carrier)
    if carriedKinds.Length > 0
        SKSE_HTTP.setStringArray(customActorValuesHandle, mConsts.KEY_ACTOR_CARRIEDKINDS, carriedKinds)
    else
        SKSE_HTTP.setBool(customActorValuesHandle, mConsts.KEY_ACTOR_CARRIESNOTHING, true)
    endIf
EndFunction

Function AddCustomPCValues(int customActorValuesHandle, Actor actorToBuildCustomValuesFor)
    if(!repository.IsVR())
        string description = repository.playerCharacterDescription1
        If (repository.playerCharacterUsePlayerDescription2)
            description = repository.playerCharacterDescription2
        EndIf
        SKSE_HTTP.setString(customActorValuesHandle, mConsts.KEY_ACTOR_PC_DESCRIPTION, description)
        SKSE_HTTP.setBool(customActorValuesHandle, mConsts.KEY_ACTOR_PC_VOICEPLAYERINPUT, repository.playerCharacterVoicePlayerInput)
        If (repository.playerCharacterVoicePlayerInput)
            SKSE_HTTP.setString(customActorValuesHandle, mConsts.KEY_ACTOR_PC_VOICEMODEL, repository.playerCharacterVoiceModel)
        EndIf
    endIf
EndFunction

int function BuildContext(bool isConversationStart = false)
    _contextHandle = SKSE_HTTP.createDictionary()
    if (isConversationStart)
        _location = (PlayerRef.GetCurrentLocation() as Form).getName()
        if _location == ""
            _location = "Skyrim"
        endIf
        SKSE_HTTP.setString(_contextHandle, mConsts.KEY_CONTEXT_LOCATION, _location)
    endIf

    if (isConversationStart || repository.playerTrackingOnWeatherChange)
        AddCurrentWeather(_contextHandle)
    endIf

    if (isConversationStart || repository.playerTrackingOnTimeChange)
        _initialTime = GetCurrentHourOfDay()
    endIf
    SKSE_HTTP.setInt(_contextHandle, mConsts.KEY_CONTEXT_TIME, _initialTime)
    SKSE_HTTP.setFloat(_contextHandle, mConsts.KEY_CONTEXT_GAMEDAYS, GameDaysPassed.GetValue() + 1) ; +1 because days start at 0

    string[] past_events = deepcopy(_ingameEvents)
    SKSE_HTTP.setStringArray(_contextHandle, mConsts.KEY_CONTEXT_INGAMEEVENTS, past_events)
    ClearIngameEvent()

    ; Add nearby actors context for action targeting
    int[] nearbyActorHandles = BuildNearbyActorsContext()
    if nearbyActorHandles && nearbyActorHandles.Length > 0
        SKSE_HTTP.setNestedDictionariesArray(_contextHandle, mConsts.KEY_CONTEXT_NEARBYACTORS, nearbyActorHandles)
    endIf
endFunction

; Whether the player (on screen and unobstructed) or one of the NPCs in the conversation has a line of sight to the actor
bool Function IsActorInSight(Actor target)
    if PlayerRef.HasLOS(target)
        return true
    endIf
    int i = 0
    While i < Participants.GetSize()
        Actor participant = Participants.GetAt(i) as Actor
        if participant && participant != PlayerRef && participant.HasLOS(target)
            return true
        endIf
        i += 1
    EndWhile
    return false
EndFunction

; Whether an actor who cannot be seen is making enough noise to be noticed: a dragon, or someone fighting close by
bool Function IsActorAudible(Actor target, float distanceInMeters)
    if target.IsDead()
        return false
    endIf
    Keyword dragonKeyword = Keyword.GetKeyword("ActorTypeDragon")
    if dragonKeyword && target.HasKeyword(dragonKeyword)
        return distanceInMeters <= 150.0
    endIf
    return target.IsInCombat() && distanceInMeters <= 40.0
EndFunction

int[] function BuildNearbyActorsContext()
    ; Scan for nearby actors. SKSE_HTTP.GetNearbyActors is not limited to a fixed number of actors.
    ; With an SKSE_HTTP.dll that does not have it yet, the older scan (at most 5 actors) is used instead
    float toMeters = 1.0 / 71.0210
    int maxReported = repository.awarenessMaxCharacters
    if maxReported < 1
        maxReported = 1
    endIf
    Actor[] nearbyActors = SKSE_HTTP.GetNearbyActors(PlayerRef, repository.awarenessDistance / toMeters, 40)
    if !nearbyActors || nearbyActors.Length == 0
        nearbyActors = Listener.ScanNearbyActors()
    endIf
    _cachedNearbyActors = nearbyActors

    if !nearbyActors || nearbyActors.Length == 0
        return Utility.CreateIntArray(0)
    endIf

    int totalEntries = nearbyActors.Length
    int[] nearbyActorHandles = Utility.CreateIntArray(totalEntries)
    int handleIndex = 0
    int i = 0
    ; The actors are ordered nearest first, so the nearest ones that can be seen or heard are the ones reported
    While i < totalEntries && handleIndex < maxReported
        Actor nearbyActor = nearbyActors[i]
        if nearbyActor != None && nearbyActor != PlayerRef && !Participants.HasForm(nearbyActor)
            ; Only characters that can actually be seen are reported. Otherwise NPCs talk about (eg) bandits
            ; who are behind a hill or around a bend, where neither they nor the player could know about them
            bool isInSight = IsActorInSight(nearbyActor)
            float distanceInMeters = PlayerRef.GetDistance(nearbyActor) * toMeters
            ; Characters that are out of sight are still reported if they can plausibly be heard
            if isInSight || IsActorAudible(nearbyActor, distanceInMeters)
                int actorHandle = SKSE_HTTP.createDictionary()
                SKSE_HTTP.setString(actorHandle, "name", nearbyActor.GetDisplayName())
                ; the game's own name for them (eg "Fisherman"): someone who never met them does not know the name they go by
                ActorBase nearbyBase = nearbyActor.GetLeveledActorBase()
                if nearbyBase
                    SKSE_HTTP.setString(actorHandle, "base_name", nearbyBase.GetName())
                endIf
                SKSE_HTTP.setFloat(actorHandle, "distance", distanceInMeters)
                SKSE_HTTP.setBool(actorHandle, "heard_only", !isInSight)
                nearbyActorHandles[handleIndex] = actorHandle
                handleIndex += 1
            endIf
        endIf
        i += 1
    EndWhile

    if handleIndex == 0
        return Utility.CreateIntArray(0)
    endIf

    if handleIndex != totalEntries
        nearbyActorHandles = Utility.ResizeIntArray(nearbyActorHandles, handleIndex)
    endIf

    return nearbyActorHandles
endFunction

int function AddCurrentWeather(int contextHandle)
    If (!PlayerRef.IsInInterior())
        int handle = SKSE_HTTP.createDictionary()
        Weather currentWeather = Weather.GetCurrentWeather()
        SKSE_HTTP.setString(handle, mConsts.KEY_CONTEXT_WEATHER_ID, currentWeather.GetFormID())
        SKSE_HTTP.setInt(handle, mConsts.KEY_CONTEXT_WEATHER_CLASSIFICATION, currentWeather.GetClassification())
        SKSE_HTTP.setNestedDictionary(contextHandle, mConsts.KEY_CONTEXT_WEATHER, handle)
    EndIf
endFunction

int function GetCurrentHourOfDay()
	float Time = GameDaysPassed.GetValue()
	Time -= Math.Floor(Time) ; Remove "previous in-game days passed" bit
	Time *= 24 ; Convert from fraction of a day to number of hours
	int Hour = Math.Floor(Time) ; Get whole hour
	return Hour
endFunction

string[] function deepcopy(string[] array_to_copy)
    string[] result = Utility.CreateStringArray(array_to_copy.Length)
    int i = 0
    While i < array_to_copy.Length
        result[i] = array_to_copy[i]
        i += 1
    EndWhile
    return result
endFunction

Function ShowRepeatingMessage(string messageToShow)
    _repeatingMessage = messageToShow
    Debug.Notification(_repeatingMessage)
    ; Repeat the message (see OnUpdate) only if reminders are enabled
    if repository.showReminderMessages
        RegisterForSingleUpdate(10)
    endIf
EndFunction

; Tells the player that Mantella is listening to the microphone. With push-to-talk enabled in Mantella, it only listens
; while the key is held, so the message is shown when the key is pressed instead of right away
Function ShowListeningMessage()
    If (repository.pushToTalkEnabled && repository.MantellaPushToTalkHotkey > 0)
        _awaitingPushToTalk = true
        If (Input.IsKeyPressed(repository.MantellaPushToTalkHotkey))
            Debug.Notification("Listening...")
        EndIf
    Else
        ShowRepeatingMessage("Listening...")
    EndIf
EndFunction

; Called when the push-to-talk key is pressed outside of menus
Function OnPushToTalkPressed()
    If (_awaitingPushToTalk)
        Debug.Notification("Listening...")
    EndIf
EndFunction

; Tells Mantella about push-to-talk after it has been changed in the mod menu. During a conversation this would
; interrupt Mantella while it waits for the player to speak, so the change is then passed on when the next conversation starts
Function SendPushToTalkSettings()
    If (IsRunning())
        return
    EndIf
    int handle = SKSE_HTTP.createDictionary()
    SKSE_HTTP.setString(handle, mConsts.KEY_REQUESTTYPE, mConsts.KEY_REQUESTTYPE_INIT)
    SKSE_HTTP.setBool(handle, mConsts.KEY_PTT_ENABLED, repository.pushToTalkEnabled)
    SKSE_HTTP.setInt(handle, mConsts.KEY_PTT_KEYCODE, repository.MantellaPushToTalkHotkey)
    SKSE_HTTP.sendLocalhostHttpRequest(handle, repository.HttpPort, mConsts.HTTP_ROUTE_MAIN)
EndFunction

Function ClearRepeatingMessage()
    _repeatingMessage = ""
EndFunction

function TriggerApproachMoveAction(Actor approachingActor)
    if !approachingActor
        return
    endIf

    int argumentsHandle = SKSE_HTTP.createDictionary()
    string[] sources = Utility.CreateStringArray(1)
    sources[0] = approachingActor.GetDisplayName()
    SKSE_HTTP.setStringArray(argumentsHandle, mConsts.ACTION_ARG_SOURCE, sources)
    SKSE_HTTP.setString(argumentsHandle, mConsts.ACTION_ARG_TARGET, PlayerRef.GetDisplayName())

    string eventName = EventInterface.EVENT_ADVANCED_ACTIONS_PREFIX + mConsts.ACTION_NPC_MOVETO
    int eventHandle = ModEvent.Create(eventName)
    if eventHandle
        ModEvent.PushForm(eventHandle, approachingActor)
        ModEvent.PushForm(eventHandle, Self as Quest)
        ModEvent.PushInt(eventHandle, argumentsHandle)
        ModEvent.Send(eventHandle)
    endIf
endFunction