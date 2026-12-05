#include "RE/Skyrim.h"
#include "SKSE/SKSE.h"
#include <OwnedItems.h>
#include <algorithm>
#include <cctype>
#include <functional>
#include <map>
#include <set>

namespace
{
constexpr float GAME_UNITS_PER_METER = 71.021f; // as the mod's scripts convert them
constexpr float MAX_SEARCH_METERS = 50.0f;
// A character knows what is theirs around their camp or home, also beyond the distance at which they notice objects in passing
constexpr float MIN_SEARCH_METERS = 30.0f;
constexpr std::int32_t SINGLE_ITEM = 1;
constexpr std::int32_t NO_LIMIT = 0;

// An item the player asked for, among those belonging to a character
struct PermittedItem
{
    float distanceToPlayer;
    RE::TESObjectREFR* reference;
    std::string lowerName;
};

std::string ToLower(std::string text)
{
    std::transform(text.begin(), text.end(), text.begin(), [](unsigned char c)
                   {
                       return static_cast<char>(std::tolower(c));
                   });
    return text;
}

bool IsOwnedBy(RE::TESObjectREFR* reference, RE::Actor* owner)
{
    RE::TESForm* referenceOwner = reference->GetOwner();
    if (referenceOwner == nullptr)
    {
        return false;
    }
    if (referenceOwner == owner->GetActorBase() || referenceOwner == owner->GetTemplateBase())
    {
        return true;
    }
    RE::TESFaction* faction = referenceOwner->As<RE::TESFaction>();
    return faction != nullptr && owner->IsInFaction(faction);
}

// Whether something can be taken by the player: an item, or something to harvest that still has its yield
// (eg the salmon hanging at a fishing camp, which are not items until they are picked)
// Writes to the log (once per kind of thing and search) what is owned by someone other than the character, to tell why
// something a character seems to own is not counted as theirs
void NoteOtherOwner(RE::TESObjectREFR* reference, const char* name, RE::Actor* owner, std::set<std::string>& noted)
{
    RE::TESForm* referenceOwner = reference->GetOwner();
    if (referenceOwner == nullptr)
    {
        return;
    }
    std::string key = std::string(name) + "/" + std::to_string(referenceOwner->GetFormID());
    if (noted.insert(key).second == false)
    {
        return;
    }
    const char* ownerName = referenceOwner->GetName();
    SKSE::log::info("'{}' near {} belongs to someone else: {} ({:08X})", name, owner->GetDisplayFullName(),
                    ownerName != nullptr ? ownerName : "", referenceOwner->GetFormID());
}

bool IsTakeable(RE::TESObjectREFR* reference, RE::TESBoundObject* base)
{
    if (base->IsInventoryObject() == true)
    {
        return true;
    }
    RE::TESProduceForm* produce = nullptr;
    RE::TESFlora* flora = base->As<RE::TESFlora>();
    RE::TESObjectTREE* tree = base->As<RE::TESObjectTREE>();
    if (flora != nullptr)
    {
        produce = flora;
    }
    else if (tree != nullptr)
    {
        produce = tree;
    }
    if (produce == nullptr || produce->produceItem == nullptr)
    {
        return false;
    }
    return (reference->GetFormFlags() & RE::TESObjectREFR::RecordFlags::kHarvested) == 0;
}

// Calls the visitor for every item lying or hanging within the distance of the owner that belongs to them
void ForEachOwnedItem(RE::Actor* owner, float maxDistanceMeters, const std::function<void(RE::TESObjectREFR*, const std::string&, float)>& visit)
{
    RE::TES* tes = RE::TES::GetSingleton();
    if (tes == nullptr || owner == nullptr || maxDistanceMeters <= 0)
    {
        return;
    }
    float radius = std::clamp(maxDistanceMeters, MIN_SEARCH_METERS, MAX_SEARCH_METERS) * GAME_UNITS_PER_METER;
    RE::NiPoint3 ownerPosition = owner->GetPosition();
    std::set<std::string> otherOwners;
    tes->ForEachReferenceInRange(owner, radius, [&](RE::TESObjectREFR* reference)
                                 {
                                     if (reference == nullptr || reference->IsDisabled() == true || reference->IsDeleted() == true)
                                     {
                                         return RE::BSContainer::ForEachResult::kContinue;
                                     }
                                     RE::TESBoundObject* base = reference->GetBaseObject();
                                     if (base == nullptr || IsTakeable(reference, base) == false)
                                     {
                                         return RE::BSContainer::ForEachResult::kContinue;
                                     }
                                     const char* name = reference->GetDisplayFullName();
                                     if (name == nullptr || name[0] == '\0')
                                     {
                                         return RE::BSContainer::ForEachResult::kContinue;
                                     }
                                     if (IsOwnedBy(reference, owner) == false)
                                     {
                                         NoteOtherOwner(reference, name, owner, otherOwners);
                                         return RE::BSContainer::ForEachResult::kContinue;
                                     }
                                     visit(reference, name, reference->GetPosition().GetDistance(ownerPosition));
                                     return RE::BSContainer::ForEachResult::kContinue;
                                 });
}

std::int32_t GetItemCount(RE::TESObjectREFR* reference)
{
    std::int32_t count = reference->extraList.GetCount();
    return count > 0 ? count : SINGLE_ITEM;
}
} // namespace

namespace OwnedItems
{
std::vector<std::string> Get(RE::StaticFunctionTag*, RE::Actor* owner, float maxDistanceMeters, std::int32_t maxCount)
{
    std::vector<std::string> result;
    if (owner == nullptr || maxCount <= 0)
    {
        return result;
    }
    try
    {
        std::map<std::string, std::pair<float, std::int32_t>> items; // name -> nearest distance, count
        ForEachOwnedItem(owner, maxDistanceMeters, [&](RE::TESObjectREFR* reference, const std::string& name, float distance)
                         {
                             std::map<std::string, std::pair<float, std::int32_t>>::iterator found = items.find(name);
                             if (found == items.end())
                             {
                                 items[name] = {distance, GetItemCount(reference)};
                             }
                             else
                             {
                                 found->second.first = std::min(found->second.first, distance);
                                 found->second.second += GetItemCount(reference);
                             }
                         });
        std::vector<std::pair<float, std::string>> sorted;
        for (const auto& [name, details] : items)
        {
            std::string text = details.second > SINGLE_ITEM ? name + " (" + std::to_string(details.second) + ")" : name;
            sorted.emplace_back(details.first, text);
        }
        std::sort(sorted.begin(), sorted.end());
        for (const std::pair<float, std::string>& entry : sorted)
        {
            if (static_cast<std::int32_t>(result.size()) >= maxCount)
            {
                break;
            }
            result.push_back(entry.second);
        }
        std::string listing;
        for (const std::string& entry : result)
        {
            listing += (listing.empty() == true ? "" : ", ") + entry;
        }
        SKSE::log::info("Belongings of {} nearby: {}", owner->GetDisplayFullName(), listing.empty() == true ? "none" : listing);
    }
    catch (const std::exception& e)
    {
        SKSE::log::warn("The items belonging to a character could not be worked out: {}", e.what());
    }
    return result;
}

std::int32_t AllowTaking(RE::StaticFunctionTag*, RE::Actor* owner, std::vector<std::string> itemNames, float maxDistanceMeters,
                         std::int32_t maxPerItem)
{
    RE::PlayerCharacter* player = RE::PlayerCharacter::GetSingleton();
    if (owner == nullptr || player == nullptr || itemNames.empty() == true)
    {
        return 0;
    }
    std::vector<std::string> wanted;
    for (const std::string& itemName : itemNames)
    {
        wanted.push_back(ToLower(itemName));
    }
    std::int32_t allowed = 0;
    try
    {
        RE::NiPoint3 playerPosition = player->GetPosition();
        std::vector<PermittedItem> found;
        ForEachOwnedItem(owner, maxDistanceMeters, [&](RE::TESObjectREFR* reference, const std::string& name, float)
                         {
                             std::string lowerName = ToLower(name);
                             if (std::find(wanted.begin(), wanted.end(), lowerName) != wanted.end())
                             {
                                 found.push_back({reference->GetPosition().GetDistance(playerPosition), reference, lowerName});
                             }
                         });
        // With a limit, the items nearest to the player are the ones they may take
        std::sort(found.begin(), found.end(), [](const PermittedItem& first, const PermittedItem& second)
                  {
                      return first.distanceToPlayer < second.distanceToPlayer;
                  });
        // ownership is changed once the search is over, as changing it affects what the search finds
        std::map<std::string, std::int32_t> allowedPerItem;
        for (const PermittedItem& item : found)
        {
            std::int32_t& allowedOfItem = allowedPerItem[item.lowerName];
            if (maxPerItem > NO_LIMIT && allowedOfItem >= maxPerItem)
            {
                continue;
            }
            item.reference->SetOwner(player->GetActorBase());
            std::int32_t count = GetItemCount(item.reference);
            allowedOfItem += count;
            allowed += count;
        }
        std::string limit = maxPerItem > NO_LIMIT ? std::to_string(maxPerItem) + " of each" : "all";
        SKSE::log::info("{} lets the player take {} item(s) ({} asked for)", owner->GetDisplayFullName(), allowed, limit);
    }
    catch (const std::exception& e)
    {
        SKSE::log::warn("The player could not be allowed to take a character's items: {}", e.what());
    }
    return allowed;
}
} // namespace OwnedItems
