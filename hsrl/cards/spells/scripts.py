"""
Tavern Spell Script Registry

Each tavern spell has an on_play effect that triggers when cast from hand.
Script classes receive (spell, game) and return an Action.

Categories:
  - GainGold: Gain N gold
  - BuffRandomFriendly: Buff a random friendly minion
  - GetRandomMinion: Get a random minion (optionally tier-filtered)
  - DiscoverMinion: Discover a minion
  - DiscoverSpell: Discover a tavern spell
  - BuffTavern: Buff minions in Bob's tavern
  - DealDamageToRandomEnemy: Deal damage to random enemy minions
  - GainKeyword: Give a specific keyword to a random friendly (permanent)
  - BuffHand: Buff a minion in hand
  - GainArmor: Gain hero armor
  - BloodGem: Play blood gems on random friendly
  - MakeGolden: Make a random friendly minion golden
  - TransformFriendly: Transform a random friendly minion
  - StealTavern: Get a random minion from Bob's tavern
"""

from __future__ import annotations

import re
import random
from typing import TYPE_CHECKING, Optional

from hsrl.core.enums import GameTag, Race, Zone
from hsrl.core.actions import (
    Action, ApplyGlobalAura, ApplyTavernSpellBonus, Buff, Destroy, GainGold, GetRandomMinion, DiscoverMinion, DiscoverSpell,
    BuffTavern, DealDamageToRandomEnemy, GainKeyword, BuffRandomTavernMinion,
    PlayBloodGems, GetBloodGem, AddToHand, TargetedAction, Summon, Transform,
    ChooseOne, ScheduleNextTurn, TriggerBattlecry, DiscoverBuddy,
    CastYoggWheel, Hit, AttackImmediately, ImproveBloodGem, CloneMinion,
    DiscoverPrize, ImproveTavernSpellBuff, PendingChoice, CastTavernSpell,
    CastGeneratedTavernSpell,
    MAX_HAND_SIZE,
)
from hsrl.core.enums import CardType as CardTypeEnum  # for local use
from hsrl.core.timewarp import (
    DiscoverPreviousWarbandMinion,
    DiscoverTimewarpCard,
    GainNextTimewarpChronum,
    SaveChronumForNextTimewarp,
    TransformHandCardIntoTimewarp,
)

if TYPE_CHECKING:
    from hsrl.core.game import Game
    from hsrl.core.entity import BaseEntity
    from hsrl.core.player import Player


# ── Helpers ─────────────────────────────────────────────────────────────────

def _targeted_friendly_buff(player: Player, atk: int = 0, health: int = 0,
                            label: str = "") -> TargetedAction:
    """Create a TargetedAction that buffs a friendly board minion.

    During RECRUIT phase, the player/RL-agent chooses the target.
    During COMBAT phase, a random target is auto-selected.
    """
    def filter_fn():
        return [m for m in player.board if not m.dead]

    def action_factory(target):
        return Buff(target, atk=atk, health=health)

    return TargetedAction(filter_fn, action_factory, label=label)


def _targeted_friendly_keyword(player: Player, keyword_tag: GameTag,
                                label: str = "") -> TargetedAction:
    """Create a TargetedAction that grants a keyword to a friendly board minion."""
    def filter_fn():
        return [m for m in player.board if not m.dead]

    def action_factory(target):
        return GainKeyword(target, keyword_tag)

    return TargetedAction(filter_fn, action_factory, label=label)


def _random_friendly(player: Player, game: Game) -> Optional[BaseEntity]:
    """Return a random living friendly minion on the board, or None.
    (Deprecated: prefer _targeted_friendly_buff for new code.)"""
    living = [m for m in player.board if not m.dead]
    return game.rng.choice(living) if living else None


def _random_hand_minion(player: Player) -> Optional[BaseEntity]:
    """Return a random minion in hand, or None."""
    from hsrl.core.minion import Minion
    minions = [e for e in player.hand if isinstance(e, Minion)]
    return player.game.rng.choice(minions) if minions else None


def _random_tavern_minion(player: Player) -> Optional[BaseEntity]:
    """Return a random minion in Bob's tavern, or None."""
    return player.game.rng.choice(player.tavern) if player.tavern else None


# ── Script Classes ──────────────────────────────────────────────────────────

class GainGoldScript:
    """Gain N gold."""

    amount = 1

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return GainGold(source.controller, cls.amount)


class GainGold2(GainGoldScript):
    amount = 2

class GainGold3(GainGoldScript):
    amount = 3

class GainGold4(GainGoldScript):
    amount = 4

class GainGold5(GainGoldScript):
    amount = 5


class BuffRandomFriendlyScript:
    """Buff a friendly minion (player-chosen during recruit, random during combat)."""

    atk = 0
    health = 0

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return _targeted_friendly_buff(
            source.controller, atk=cls.atk, health=cls.health,
            label=f"Buff +{cls.atk}/+{cls.health}",
        )


class FortifyScript(BuffRandomFriendlyScript):
    """Give a minion +1/+1."""
    atk = 1
    health = 1


class FleetingVigorScript(BuffRandomFriendlyScript):
    """Give a minion +2/+2."""
    atk = 2
    health = 2


class TheApplesScript:
    """Give minions in the Tavern +1/+2."""
    atk = 1
    health = 2

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return BuffTavern(source.controller, atk=cls.atk, health=cls.health)


class AzeriteEmpowermentScript(BuffRandomFriendlyScript):
    """Give a minion +4/+4."""
    atk = 4
    health = 4


class SacredGiftScript(BuffRandomFriendlyScript):
    """Give a minion +5/+5."""
    atk = 5
    health = 5


class CorruptedCupcakesScript(BuffRandomFriendlyScript):
    """Give a minion +3/+2."""
    atk = 3
    health = 2


class ShiftingTideScript(BuffRandomFriendlyScript):
    """Give a minion +1/+1 twice. If it's a Naga, repeat again (4x total)."""
    atk = 1
    health = 1

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            is_naga = target.race in (Race.NAGA, Race.ALL)
            loops = 4 if is_naga else 2
            actions = [
                Buff(target, atk=1, health=1, apply_tavern_spell_bonus=False)
                for _ in range(loops)
            ]
            actions.append(ApplyTavernSpellBonus(target))
            return actions

        return TargetedAction(filter_fn, action_factory,
                              label="Shifting Tide — +1/+1 (x2, x4 for Naga)")


class HealthyBountyScript:
    """Give four friendly minions +4 Health."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        living = [m for m in source.controller.board if not m.dead]
        targets = game.rng.sample(living, min(4, len(living)))
        return [Buff(t, health=4) for t in targets] if targets else None


class HostileBountyScript:
    """Give four friendly minions +4 Attack."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        living = [m for m in source.controller.board if not m.dead]
        targets = game.rng.sample(living, min(4, len(living)))
        return [Buff(t, atk=4) for t in targets] if targets else None


class SelfishBountyScript:
    """Give your left-most minion +6/+6."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        return Buff(board[0], atk=6, health=6) if board else None


class SanctifyScript:
    """Give your minions with Divine Shield +6 Attack."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        ds_minions = [m for m in source.controller.board
                      if not m.dead and m.get_tag(GameTag.DIVINE_SHIELD)]
        if ds_minions:
            return [Buff(t, atk=6) for t in ds_minions]
        return None


class MenagerieTablewareScript:
    """Give your minions +3/+3. Repeat for each different friendly minion type."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        if not board:
            return None
        unique_types = set()
        for m in board:
            r = m.race
            if r and r not in (Race.INVALID, Race.NONE, Race.ALL):
                unique_types.add(r)
        repeat_count = max(1, len(unique_types))
        actions = []
        for _ in range(repeat_count):
            for m in board:
                actions.append(Buff(m, atk=3, health=3))
        return actions


class WaveOfGoldScript:
    """Give your minions +3/+2. Give Golden ones another +3/+2."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        if not board:
            return None
        actions = [Buff(m, atk=3, health=2) for m in board]
        for m in board:
            if m.is_golden:
                actions.append(Buff(m, atk=3, health=2))
        return actions


class DeepwaterClanScript:
    """Give a minion +2/+2. Give your Murlocs +2/+2."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            actions = [Buff(target, atk=2, health=2)]
            murlocs = [m for m in source.controller.board
                       if not m.dead and m.race in (Race.MURLOC, Race.ALL)]
            for m in murlocs:
                actions.append(Buff(m, atk=2, health=2))
            return actions

        return TargetedAction(filter_fn, action_factory,
                              label="Deepwater Clan — +2/+2 (target + Murlocs)")


class QueensCommandScript:
    """Give your minions +2/+2. Give all your Naga another +2/+2."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        if not board:
            return None
        actions = [Buff(m, atk=2, health=2) for m in board]
        for m in board:
            if m.race in (Race.NAGA, Race.ALL):
                actions.append(Buff(m, atk=2, health=2))
        return actions


class BackToBackScript:
    """Give a minion +4/+4. Future Back to Backs give an extra +4/+4 per cast."""

    _counter_tag = GameTag.IMPROVE_COUNTER

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        extra = source.controller.get_tag(GameTag.IMPROVE_COUNTER, 0) * 4

        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return Buff(target, atk=4 + extra, health=4 + extra)

        # Increment counter for future casts
        current = source.controller.get_tag(GameTag.IMPROVE_COUNTER, 0)
        source.controller.set_tag(GameTag.IMPROVE_COUNTER, current + 1)

        return TargetedAction(filter_fn, action_factory,
                              label=f"Back to Back — +{4+extra}/+{4+extra}")


class EyesEarthMotherScript:
    """Choose a friendly minion from Tier 4 or below. Make it Golden."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board
                    if not m.dead and not m.is_golden
                    and m.get_tag(GameTag.TECH_LEVEL, 0) <= 4]

        def action_factory(target):
            target.set_tag(GameTag.GOLDEN, True)
            target.atk = target.atk * 2
            target.health = target.health * 2
            return None

        return TargetedAction(filter_fn, action_factory,
                              label="Eyes of Earth Mother — Make T≤4 Golden")


class MountingAvalancheScript:
    """Sell a friendly minion. Give its stats to your left-most Elemental."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            stolen_atk = target.atk
            stolen_health = target.health
            elementals = [m for m in source.controller.board
                          if not m.dead and m != target and m.race in (Race.ELEMENTAL, Race.ALL)]
            actions = [Destroy(target)]
            if elementals:
                elem = elementals[0]  # left-most Elemental
                actions.append(Buff(elem, atk=stolen_atk, health=stolen_health))
            return actions

        return TargetedAction(filter_fn, action_factory,
                              label="Mounting Avalanche — Sell → Elemental")


class ChannelDevourerScript:
    """Sell a friendly minion. Give its stats to a random friendly minion."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            stolen_atk = target.atk
            stolen_health = target.health
            others = [m for m in source.controller.board
                      if not m.dead and m != target]
            actions = [Destroy(target)]
            if others:
                receiver = game.rng.choice(others)
                actions.append(Buff(receiver, atk=stolen_atk, health=stolen_health))
            return actions

        return TargetedAction(filter_fn, action_factory,
                              label="Channel the Devourer — Sell → random")


class FriendlyBountyScript:
    """Get a random minion of your most common type."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        race_counts: dict = {}
        for m in board:
            r = m.race
            if r and r not in (Race.INVALID, Race.NONE, Race.ALL):
                race_counts[r] = race_counts.get(r, 0) + 1
        if not race_counts:
            return GetRandomMinion(source.controller)
        most_common = max(race_counts, key=race_counts.get)
        return GetRandomMinion(source.controller, race=most_common)


class EonarsFavorScript:
    """Choose a minion. Give minions of its type in the Tavern +3/+3 this game."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            chosen_race = target.race
            if not chosen_race or chosen_race in (Race.INVALID, Race.NONE, Race.ALL):
                return None
            return BuffTavern(source.controller, atk=3, health=3,
                              race_filter=chosen_race)

        return TargetedAction(filter_fn, action_factory,
                              label="Eonar's Favor — Buff Tavern by type")


class GetRandomMinionScript:
    """Get a random minion matching tier/race filters."""

    min_tier = None
    max_tier = None
    race = None

    use_discover = False  # Set True for DiscoverMinion instead of random

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        if cls.use_discover:
            from hsrl.core.actions import DiscoverMinion
            return DiscoverMinion(
                source.controller,
                min_tier=cls.min_tier,
                max_tier=cls.max_tier,
                race=cls.race,
            )
        return GetRandomMinion(
            source.controller,
            min_tier=cls.min_tier,
            max_tier=cls.max_tier,
            race=cls.race,
        )


class RecruitATraineeScript(GetRandomMinionScript):
    """Get a random Tier 1 minion."""
    max_tier = 1


class HastyExcavationScript(GetRandomMinionScript):
    """Get a random Tier 2 minion."""
    max_tier = 2


class ANewSproutScript(GetRandomMinionScript):
    """Discover a Tier 1 minion (zhCN: 发现一个等级1的随从)."""
    max_tier = 1
    use_discover = True


class PortalInAFountainScript(GetRandomMinionScript):
    """Get a random Tier 3 minion."""
    max_tier = 3


class PortalInACrystalScript(GetRandomMinionScript):
    """Get a random Tier 4 minion."""
    max_tier = 4


class UpperHandScript(GetRandomMinionScript):
    """Get a random minion from a tier higher than your tavern."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        tier = source.controller.tavern_tier
        return GetRandomMinion(source.controller, min_tier=tier + 1)


class HiredHeadhunterScript(GetRandomMinionScript):
    """Discover a Battlecry minion (zhCN: 发现一张战吼随从牌)."""
    pass  # No tier filter
    use_discover = True


class SearchThroughTimeScript(GetRandomMinionScript):
    """Discover a minion of your current tier, locked in hand 1 turn."""
    use_discover = True

    @classmethod
    def on_play(cls, source, game):
        tier = source.controller.tavern_tier
        from hsrl.core.actions import DiscoverMinion
        return DiscoverMinion(
            source.controller,
            min_tier=tier,
            max_tier=tier,
        )


class DiscoverMinionScript:
    """Discover a minion."""

    max_tier = None
    race = None

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return DiscoverMinion(
            source.controller,
            max_tier=cls.max_tier,
            race=cls.race,
        )


class ChefsChoiceScript(DiscoverMinionScript):
    """Choose a minion. Get a different minion of the same type."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead and m.race not in (Race.INVALID, Race.NONE)
            ]

        def action_factory(target):
            race = None if target.race == Race.ALL else target.race
            return DiscoverMinion(
                source.controller,
                race=race,
                exclude_card_id=target.get_tag(GameTag.CARD_ID),
            )

        return TargetedAction(filter_fn, action_factory, label="Chef's Choice")


class HallowedRitualScript(DiscoverMinionScript):
    """Discover a Tier 7 minion."""
    max_tier = 7


class TombTurningScript(DiscoverMinionScript):
    """Discover an Undead."""
    race = Race.UNDEAD


class PerfectVisionScript(DiscoverMinionScript):
    """Discover a minion."""
    pass


class CloningConchScript(DiscoverMinionScript):
    """Discover a copy of a friendly minion (player-chosen target during recruit)."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            race_val = target.get_tag(GameTag.RACE, Race.NONE)
            if race_val and race_val != Race.NONE and race_val != Race.INVALID:
                return DiscoverMinion(source.controller, race=race_val)
            return None
        return TargetedAction(filter_fn, action_factory,
                              label="Discover copy of minion's race")
        return DiscoverMinion(source.controller)


class ContractedCorpseScript(DiscoverMinionScript):
    """Discover an Undead minion."""
    race = Race.UNDEAD


class DiscoverSpellScript:
    """Discover a tavern spell."""

    max_tier = None

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return DiscoverSpell(source.controller, max_tier=cls.max_tier)


class LeafThroughPagesScript(DiscoverSpellScript):
    """Discover a Tier 1 or 2 spell."""
    max_tier = 2


class PlanarTelescopeScript(DiscoverSpellScript):
    """Discover a Tier 3 or 4 spell."""
    max_tier = 4


class MisplacedTeaSetScript(DiscoverSpellScript):
    """Discover a spell."""
    pass


class KnockoffWisdomballScript(DiscoverSpellScript):
    """Discover 2 spells."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return [DiscoverSpell(source.controller), DiscoverSpell(source.controller)]


class ArcaneAbsorptionScript(DiscoverSpellScript):
    """Discover a spell."""
    pass


class LostStaffOfHamuulScript(DiscoverSpellScript):
    """Discover a spell."""
    pass


class BuffTavernScript:
    """Buff minions in Bob's tavern."""

    atk = 0
    health = 0

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        return BuffTavern(source.controller, atk=cls.atk, health=cls.health)


class ShinyRingScript:
    """Give your minions +1/+1."""
    atk = 1
    health = 1

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        return [Buff(m, atk=cls.atk, health=cls.health) for m in board] if board else None


class MightOfStormwindScript:
    """Give four random friendly minions +2/+1."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        targets = game.rng.sample(board, min(4, len(board)))
        return [Buff(t, atk=2, health=1) for t in targets] if targets else None


class ConflagrationScript(BuffTavernScript):
    """Give tavern minions +2/+0."""
    atk = 2
    health = 0


class EasterlyWindsScript(BuffTavernScript):
    """Give tavern minions +1/+2."""
    atk = 1
    health = 2


class SaloonsFinestScript(BuffTavernScript):
    """Give tavern minions +2/+2."""
    atk = 2
    health = 2


class TimeManagementScript(BuffTavernScript):
    """Give tavern minions +1/+1."""
    atk = 1
    health = 1


class DealDamageToRandomEnemyScript:
    """Deal N damage to random enemy minion."""

    amount = 1
    count = 1

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        # DealDamageToRandomEnemy damages random enemy minions of the given player
        return DealDamageToRandomEnemy(source.controller, cls.amount, cls.count)


class PointyArrowScript(DealDamageToRandomEnemyScript):
    """Deal 3 damage to a random enemy minion."""
    amount = 3


class GainKeywordScript:
    """Give a specific keyword to a friendly minion (player-chosen during recruit)."""

    keyword = None

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        if cls.keyword is None:
            return None
        return _targeted_friendly_keyword(source.controller, cls.keyword,
                                          label=f"Grant {cls.keyword}")


class BoonOfBeetlesScript(GainKeywordScript):
    """Give a friendly minion Taunt."""
    keyword = GameTag.TAUNT


class TrickyTrousersScript(GainKeywordScript):
    """Give a friendly minion a random keyword."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            keywords = [GameTag.TAUNT, GameTag.DIVINE_SHIELD, GameTag.WINDFURY, GameTag.REBORN]
            return GainKeyword(target, game.rng.choice(keywords))
        return TargetedAction(filter_fn, action_factory, label="Grant random keyword")


class DefendersRitesScript(GainKeywordScript):
    """Give a friendly minion Taunt and Divine Shield."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            return [GainKeyword(target, GameTag.TAUNT),
                    GainKeyword(target, GameTag.DIVINE_SHIELD)]
        return TargetedAction(filter_fn, action_factory,
                              label="Grant Taunt + Divine Shield")


class NaturalBlessingScript(GainKeywordScript):
    """Give a friendly minion random keyword from {Taunt, DS, Reborn}."""
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            keywords = [GameTag.TAUNT, GameTag.DIVINE_SHIELD, GameTag.REBORN]
            return GainKeyword(target, game.rng.choice(keywords))
        return TargetedAction(filter_fn, action_factory,
                              label="Grant random blessing")


class BuffHandScript:
    """Buff a random minion in hand."""

    atk = 0
    health = 0

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        target = _random_hand_minion(source.controller)
        if target:
            return Buff(target, atk=cls.atk, health=cls.health)
        # Fallback: buff a random tavern minion if hand is empty
        return BuffRandomTavernMinion(source.controller, atk=cls.atk, health=cls.health)


class TavernDishBananaScript(BuffHandScript):
    """Give a minion in hand +1/+1."""
    atk = 1
    health = 1


class BloodGemScript:
    """Play blood gems on a friendly minion (player-chosen during recruit)."""

    count = 1

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            return PlayBloodGems(target, count=cls.count)
        return TargetedAction(filter_fn, action_factory,
                              label=f"Play {cls.count} Blood Gem(s)")


class GemConfiscationScript(BloodGemScript):
    """Play 2 Blood Gems on a friendly minion."""
    count = 2


class MakeGoldenScript:
    """Make a friendly minion Golden (player-chosen during recruit)."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board
                    if not m.dead and not m.is_golden]
        def action_factory(target):
            target.set_tag(GameTag.GOLDEN, True)
            target.atk = target.atk * 2
            target.health = target.health * 2
            return None
        return TargetedAction(filter_fn, action_factory,
                              label="Make minion Golden")


class TransformFriendlyScript:
    """Transform a friendly minion (player-chosen during recruit)."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.actions import Transform

        def filter_fn():
            return [m for m in source.controller.board if not m.dead]
        def action_factory(target):
            tier = target.tech_level
            pool = game.minion_pool._pools.get(tier, [])
            if not pool:
                return None
            new_id = game.rng.choice(sorted(set(pool)))
            return Transform(target, new_id)
        return TargetedAction(filter_fn, action_factory,
                              label="Transform minion")


class GainArmorScript:
    """Gain hero armor."""

    amount = 0

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        player = source.controller
        player.set_tag(GameTag.ARMOR, player.armor + cls.amount)
        return None


class ArmorStashScript(GainArmorScript):
    """Gain 5 Armor."""
    amount = 5


class StealTavernScript:
    """Get a random minion from Bob's tavern."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        minion = _random_tavern_minion(source.controller)
        if minion:
            source.controller.tavern.remove(minion)
            return AddToHand(source.controller, minion.data.id)
        return None


# ── Current generated Tavern spell scripts ──────────────────────────────────

class _RestorePlayerTag(Action):
    def __init__(self, player: Player, tag: GameTag, previous):
        super().__init__()
        self.player = player
        self.tag = tag
        self.previous = previous

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        self.player.set_tag(self.tag, self.previous)
        self.player._until_next_turn_restore_values.pop(self.tag, None)


class _SetPlayerTagUntilNextTurn(Action):
    def __init__(self, player: Player, tag: GameTag, value=True):
        super().__init__()
        self.player = player
        self.tag = tag
        self.value = value

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        pending_restores = self.player._until_next_turn_restore_values
        should_schedule_restore = self.tag not in pending_restores
        if should_schedule_restore:
            pending_restores[self.tag] = self.player.get_tag(self.tag, False)
        self.player.set_tag(self.tag, self.value)
        if should_schedule_restore:
            game.queue_action(
                ScheduleNextTurn(
                    self.player,
                    _RestorePlayerTag(self.player, self.tag, pending_restores[self.tag]),
                ),
            )


class _LoseGold(Action):
    def __init__(self, player: Player, amount: int):
        super().__init__()
        self.player = player
        self.amount = amount

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        self.player.set_tag(GameTag.GOLD, max(0, self.player.gold - self.amount))


class BrannsBlessingSpellScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _SetPlayerTagUntilNextTurn(source.controller, GameTag.BATTLECRY_DOUBLED, True)


class RecklessInvestmentScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return [
            GainGold(source.controller, 3),
            ScheduleNextTurn(source.controller, _LoseGold(source.controller, 2)),
        ]


class _StealRandomTavernCards(Action):
    def __init__(self, player: Player, count: int = 1, race=None):
        super().__init__()
        self.player = player
        self.count = count
        self.race = race

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        from hsrl.core.enums import Zone

        for _ in range(self.count):
            candidates = [
                m for m in self.player.tavern
                if not m.dead
                and (self.race is None or m.race in (self.race, Race.ALL))
            ]
            if not candidates or len(self.player.hand) >= 10:
                return
            chosen = game.rng.choice(candidates)
            self.player.tavern.remove(chosen)
            game.add_to_hand(self.player, chosen)


class PlunderSeekerScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        pirates = [
            m for m in source.controller.board
            if not m.dead and m.race in (Race.PIRATE, Race.ALL)
        ]
        return _StealRandomTavernCards(source.controller, count=len(pirates))


class TopOfTheBeanstalkScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverMinion(source.controller, min_tier=6, max_tier=6)


class TitusTributeScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _SetPlayerTagUntilNextTurn(source.controller, GameTag.DEATHRATTLE_DOUBLED, True)


class JawsOfFateScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return CastYoggWheel(source.controller)


class BuddyUpScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverBuddy(source.controller)


class DreamersEmbraceScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead and m.battlecry]

        def action_factory(target):
            return TriggerBattlecry(target)

        return TargetedAction(filter_fn, action_factory, label="Trigger friendly Battlecry")


class LanternLightSpellScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        tier = source.controller.tavern_tier

        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return Buff(target, atk=tier, health=tier)

        return TargetedAction(filter_fn, action_factory, label=f"Lantern Light +{tier}/+{tier}")


class PrimalStaffScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _SetPlayerTagUntilNextTurn(source.controller, GameTag.END_OF_TURN_DOUBLED, True)


class TheRoadLessTraveledScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return ChooseOne([
            ("Get a Tier 6 minion", GetRandomMinion(source.controller, min_tier=6, max_tier=6)),
            ("Get two Tier 5 minions", [
                GetRandomMinion(source.controller, min_tier=5, max_tier=5),
                GetRandomMinion(source.controller, min_tier=5, max_tier=5),
            ]),
        ])


class ForestsBountyScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def target_buff(target):
            return Buff(target, atk=12, health=12)

        board_buffs = [Buff(m, atk=2, health=2) for m in source.controller.board if not m.dead]
        return ChooseOne([
            ("Give a minion +12/+12", TargetedAction(filter_fn, target_buff, label="+12/+12")),
            ("Give your minions +2/+2", board_buffs),
        ])


class BoundlessPotentialScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        tier = source.controller.tavern_tier
        return ChooseOne([
            ("Discover minion of your Tier", DiscoverMinion(source.controller, min_tier=tier, max_tier=tier)),
            ("Discover Tavern spell of your Tier", DiscoverSpell(source.controller, min_tier=tier, max_tier=tier)),
        ])


class MaraudersContractScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _StealRandomTavernCards(source.controller, count=1, race=Race.PIRATE)


class BladeOfAmbitionScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            board = [m for m in source.controller.board if not m.dead]
            if not board:
                return None
            max_atk = max(m.atk for m in board)
            max_health = max(m.max_health for m in board)
            return Buff(target, atk=max_atk - target.atk, health=max_health - target.max_health)

        return TargetedAction(filter_fn, action_factory, label="Match highest stats")


class SeafoodStewScript:
    KEYWORDS = [
        GameTag.TAUNT,
        GameTag.DIVINE_SHIELD,
        GameTag.POISONOUS,
        GameTag.VENOMOUS,
        GameTag.REBORN,
        GameTag.WINDFURY,
        GameTag.CLEAVE,
    ]

    @classmethod
    def on_play(cls, source: BaseEntity, game: Game) -> Action:
        count = sum(
            1 for keyword in cls.KEYWORDS
            if any(m.has_tag(keyword) for m in source.controller.board if not m.dead)
        )

        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return Buff(target, atk=count, health=count)

        return TargetedAction(filter_fn, action_factory, label=f"Seafood Stew +{count}/+{count}")


class AlignTheElementsScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return BuffTavern(source.controller, atk=3, health=3, race_filter=Race.ELEMENTAL)


class HauntedCarapaceScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        return [Buff(m, atk=3, health=1, temporary=True) for m in board] or None


class NimbleWingbeatScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead and m.race in (Race.DRAGON, Race.ALL)
            ]

        def action_factory(target):
            return [Buff(target, health=8), GainKeyword(target, GameTag.WINDFURY)]

        return TargetedAction(filter_fn, action_factory, label="Dragon +8 Health and Windfury")


class MurkysFishScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        count = sum(
            1 for m in source.controller.board
            if not m.dead and m.race in (Race.MURLOC, Race.ALL)
        )

        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead and m.race in (Race.MURLOC, Race.ALL)
            ]

        def action_factory(target):
            return Buff(target, atk=count, health=count)

        return TargetedAction(filter_fn, action_factory, label=f"Murky's Fish +{count}/+{count}")


# ── Spell Script Registry ───────────────────────────────────────────────────
# Maps card_id → script_class with on_play(source, game) → Action

class DeepBluesScript:
    """
    Natural language: Give a minion +2/+2 until next turn. Improve your future
    Deep Blues.

    Formal spec:
      1. Get IMPROVE_COUNTER from player; base bonus = 2 (from XML data)
      2. Increment counter for future uses
      3. Apply targeted buff: + (2 + counter) ATK, + (2 + counter) HEALTH, temporary=True
      4. Temporary buffs are cleared at end of combat / end of recruit phase

    Test: first use gives +2/+2 temp; second gives +3/+3 temp.
    """
    BASE_ATK = 2
    BASE_HEALTH = 2

    @staticmethod
    def on_play(source, game):
        player = source.controller
        counter = player.get_tag(GameTag.IMPROVE_COUNTER, 0)
        player.set_tag(GameTag.IMPROVE_COUNTER, counter + 1)
        bonus_atk = DeepBluesScript.BASE_ATK + counter
        bonus_health = DeepBluesScript.BASE_HEALTH + counter

        def filter_fn():
            return [m for m in player.board if not m.dead]

        def action_factory(target):
            return Buff(target, atk=bonus_atk, health=bonus_health, temporary=True)

        return TargetedAction(filter_fn, action_factory,
                            label=f"Deep Blues (+{bonus_atk}/+{bonus_health})")


class EscapeEruptionScript:
    """
    Natural language: Choose One - Give your minions +4 Attack; or +4 Health.

    Formal spec:
      1. Present ChooseOne with two options:
         a. "+4 Attack" → Buff each friendly minion +4 ATK
         b. "+4 Health" → Buff each friendly minion +4 Health
      2. Apply the chosen buff to all friendly minions on the board.

    Test: verify choosing Attack gives all +4 ATK; choosing Health gives all +4 Health.
    """
    @staticmethod
    def on_play(source, game):
        player = source.controller
        board = [m for m in player.board if not m.dead]
        if not board:
            return None

        atk_buffs = [Buff(m, atk=4, health=0) for m in board]
        hp_buffs = [Buff(m, atk=0, health=4) for m in board]

        return ChooseOne([
            ("+4 Attack to all", atk_buffs),
            ("+4 Health to all", hp_buffs),
        ])


class _NotYetImplementedScript:
    """Placeholder for spells that require new engine mechanics.

    Returns None (no effect) rather than prompting for a target and doing nothing.
    See card text for intended behavior.
    """

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return None


class RobustEvolutionScript:
    """Transform a friendly minion into one of a higher Tier. It keeps its stats.

    Formal spec:
      1. TargetedAction: player selects a friendly board minion
      2. Find all pool minion IDs with tier > target's tier
      3. Randomly pick one, Transform(target, new_id)
    Test: transform a T1 minion into random T2+ minion, stats preserved.
    """

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            from hsrl.core.card_db import CARDS
            target_tier = target.tech_level
            candidates = []
            for cid, data in CARDS._cards.items():
                if (data.cardtype == CardTypeEnum.MINION
                        and not cid.startswith("EXAMPLE_")
                        and not cid.startswith("BGDUO")
                        and data.tech_level > target_tier):
                    candidates.append(cid)
            if not candidates:
                return None
            new_id = game.rng.choice(candidates)
            return Transform(target, new_id)

        return TargetedAction(filter_fn, action_factory,
                              label="Robust Evolution — transform to higher tier")


# ── Tier 3-7 spell scripts ─────────────────────────────────────────────────

class TemperatureShiftScript:
    """Get a Fire Baller (BG31_816) and a Snow Baller (BG31_818)."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        actions = []
        for token_id in ("BG31_816", "BG31_818"):
            if len(source.controller.hand) < 10:
                actions.append(AddToHand(source.controller, token_id))
        return actions if actions else None


class SpitescaleSpecialScript:
    """Get 3 random Spellcraft spells of different types."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.card_db import CARDS
        spellcraft_spells = [
            cid for cid, data in CARDS._cards.items()
            if (data.cardtype == CardTypeEnum.SPELL
                and not cid.startswith("EXAMPLE_")
                and data.tags.get(GameTag.SPELLCRAFT))
        ]
        if not spellcraft_spells:
            return None
        chosen = game.rng.sample(spellcraft_spells,
                                 min(3, len(spellcraft_spells)))
        actions = []
        for cid in chosen:
            if len(source.controller.hand) < 10:
                actions.append(AddToHand(source.controller, cid))
        return actions if actions else None


class BroodOfNozdormuScript:
    """Start of Combat: Double your left-most minion's stats."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        if not board:
            return None
        leftmost = board[0]
        return Buff(leftmost, atk=leftmost.atk, health=leftmost.max_health)


class SharingIsCaringScript:
    """Start of Combat: Summon a copy of your left-most minion."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        board = [m for m in source.controller.board if not m.dead]
        if not board:
            return None
        if len(board) >= 7:
            return None
        leftmost = board[0]
        copy_minion = game.create_minion(leftmost.data.id)
        if copy_minion is None:
            return None
        # Copy stats and keywords
        copy_minion.set_tag(GameTag.BASE_ATK, leftmost.atk)
        copy_minion.set_tag(GameTag.BASE_HEALTH, leftmost.max_health)
        copy_minion.set_tag(GameTag.HEALTH, leftmost.health)
        if leftmost.is_golden:
            copy_minion.set_tag(GameTag.GOLDEN, True)
        return Summon(source.controller, copy_minion)


class ButcheringScript:
    """Destroy a friendly Undead. Your Undead gain Attack equal to its Tier.

    Current Battlegrounds text is a "wherever they are" effect: the destroyed
    minion's Tavern Tier becomes a permanent Undead aura, not a copy of its
    already-buffed Attack.
    """

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board
                    if not m.dead and m.race in (Race.UNDEAD, Race.ALL)]

        def action_factory(target):
            atk_val = max(0, int(getattr(target, "tech_level", 1) or 0))
            return [
                Destroy(target),
                ApplyGlobalAura(source.controller, atk=atk_val, health=0, race_filter=Race.UNDEAD),
            ]

        return TargetedAction(filter_fn, action_factory,
                              label="Destroy Undead -> Undead gain Tier ATK wherever")


# ── Current ordinary Tavern spell scripts ──────────────────────────────────

def _is_poolish_minion(card_id: str, data) -> bool:
    if data.cardtype != CardTypeEnum.MINION:
        return False
    if data.tech_level not in range(1, 8):
        return False
    if card_id.startswith("EXAMPLE_") or card_id.endswith("_G"):
        return False
    if "Buddy" in card_id or "buddy" in card_id.lower():
        return False
    if re.search(r"t\d*$", card_id) and len(card_id) > 3:
        return False
    return True


def _magnetic_mech_ids(game: Game) -> list[str]:
    return [
        cid for cid, data in game.card_db._cards.items()
        if _is_poolish_minion(cid, data)
        and data.race in (Race.MECH, Race.ALL)
        and data.tags.get(GameTag.MAGNETIC, False)
    ]


def _dragon_board(player: Player) -> list:
    return [
        m for m in player.get_board_minions()
        if m.race in (Race.DRAGON, Race.ALL)
    ]


def _call_static_or_previous_end_of_turn(minion: BaseEntity, game: Game):
    previous = getattr(minion, "_echoing_roar_previous_end_of_turn", None)
    if previous is not None:
        return previous(minion, game) if callable(previous) else previous

    if minion.data.scripts:
        fn = getattr(minion.data.scripts, "end_of_turn", None)
        if fn is not None:
            return fn(minion, game) if callable(fn) else fn
    return None


def _echoing_roar_end_of_turn(minion: BaseEntity, game: Game):
    actions = []
    previous_result = _call_static_or_previous_end_of_turn(minion, game)
    if previous_result is not None:
        if isinstance(previous_result, (list, tuple)):
            actions.extend(previous_result)
        else:
            actions.append(previous_result)

    count = minion.get_tag(GameTag.ECHOING_ROAR_COUNT, 0)
    if count > 0:
        actions.append(Buff(minion, atk=2 * count, health=2 * count))
    return actions or None


def _draw_exact_tier_card(game: Game, card_type: CardTypeEnum, tier: int) -> Optional[str]:
    tier = min(7, max(1, tier))
    if card_type == CardTypeEnum.MINION and game.minion_pool is not None:
        drawn = game.minion_pool.draw(
            tier,
            count=1,
            min_tier=tier,
            race_filter=game.active_tribes,
        )
        return drawn[0] if drawn else None

    if card_type == CardTypeEnum.SPELL and game.spell_pool is not None:
        candidates = list(game.spell_pool._pools.get(tier, []))
        if candidates:
            card_id = game.rng.choice(candidates)
            game.spell_pool._remove_from_pool(card_id)
            return card_id

    candidates = []
    for cid, data in game.card_db._cards.items():
        if data.cardtype != card_type or data.tech_level != tier:
            continue
        if card_type == CardTypeEnum.MINION and not _is_poolish_minion(cid, data):
            continue
        if card_type == CardTypeEnum.SPELL and not data.tags.get("is_pool_spell", False):
            continue
        candidates.append(cid)
    return game.rng.choice(candidates) if candidates else None


class _AddRandomMagneticMech(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        candidates = _magnetic_mech_ids(game)
        if candidates:
            game.queue_action(AddToHand(self.player, game.rng.choice(candidates)), source=source)


class _LimitedTurnEndAction(Action):
    def __init__(self, player: Player, turns: int):
        super().__init__()
        self.player = player
        self.remaining = turns
        self.listener = None

    def _expire(self, source: BaseEntity, game: Game) -> None:
        if self.listener is not None:
            game.unregister_listener(source, self.listener)


class _ScavengeForPartsTurnEnd(_LimitedTurnEndAction):
    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.remaining <= 0:
            self._expire(source, game)
            return
        game.queue_action(_AddRandomMagneticMech(self.player), source=source)
        self.remaining -= 1
        if self.remaining <= 0:
            self._expire(source, game)


class _GuzzleTheGoopTurnEnd(_LimitedTurnEndAction):
    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.remaining <= 0:
            self._expire(source, game)
            return
        for minion in _dragon_board(self.player):
            game.queue_action(Buff(minion, atk=4), source=source)
        self.remaining -= 1
        if self.remaining <= 0:
            self._expire(source, game)


class ScavengeForPartsScript:
    """At the end of your turn, get a random Magnetic minion. Lasts 3 turns."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, TURN_END

        action = _ScavengeForPartsTurnEnd(source.controller, turns=3)
        listener = EventListener(TURN_END, action=action)
        action.listener = listener
        game.register_listener(source, listener)
        return None


class GuzzleTheGoopScript:
    """At the end of your turn, give your Dragons +4 Attack. Lasts 3 turns."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, TURN_END

        action = _GuzzleTheGoopTurnEnd(source.controller, turns=3)
        listener = EventListener(TURN_END, action=action)
        action.listener = listener
        game.register_listener(source, listener)
        return None


class _SwapWithRandomTavernMinion(Action):
    def __init__(self, player: Player, target):
        super().__init__()
        self.player = player
        self.target = target

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.target not in self.player.board or self.target.dead:
            return
        candidates = [
            m for m in self.player.tavern
            if m.get_tag(GameTag.CARDTYPE) == CardTypeEnum.MINION and not m.dead
        ]
        if not candidates:
            return

        chosen = game.rng.choice(candidates)
        position = self.player.board.index(self.target)
        self.player.board.remove(self.target)
        self.target.zone = Zone.TAVERN
        self.target.controller = self.player
        self.player.tavern.append(self.target)
        game.move_to_board(self.player, chosen, position=position)


class FluidityScript:
    """Swap a friendly non-Golden minion with a random one in the Tavern."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead and not m.is_golden
            ]

        def action_factory(target):
            return _SwapWithRandomTavernMinion(source.controller, target)

        return TargetedAction(filter_fn, action_factory, label="Swap with Tavern minion")


class _SummonTumblingAssassin(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        token = game.create_minion("BG28_641t")
        if token is None:
            return
        game.queue_action(Summon(self.player, token), source=source)
        game.queue_action(AttackImmediately(token), source=source)


class ToxicTumbleweedScript:
    """Start of Combat: Summon a 1/1 Tumbling Assassin with Venomous. It attacks immediately."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, START_OF_COMBAT

        game.register_listener(source, EventListener(
            START_OF_COMBAT,
            action=_SummonTumblingAssassin(source.controller),
            condition=lambda player: player is source.controller,
            once=True,
        ))
        return None


class _RitualOfGrowth(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        old_tavern = list(self.player.tavern)
        self.player.tavern.clear()
        for old_card in old_tavern:
            old_card.zone = Zone.REMOVED
            card_type = old_card.get_tag(GameTag.CARDTYPE)
            tier = old_card.get_tag(GameTag.TECH_LEVEL, 1) + 1
            new_id = _draw_exact_tier_card(game, card_type, tier)
            if new_id is None:
                continue
            if card_type == CardTypeEnum.SPELL:
                new_card = game.create_spell(new_id)
            else:
                new_card = game.create_minion(new_id)
            if new_card is None:
                continue
            new_card.controller = self.player
            new_card.zone = Zone.TAVERN
            self.player.tavern.append(new_card)


class RitualOfGrowthScript:
    """Replace all cards in the Tavern with ones of a Tier higher."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _RitualOfGrowth(source.controller)


class EchoingRoarScript:
    """Give a friendly minion 'At the end of your turn, gain +2/+2.'"""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            current = target.get_tag(GameTag.ECHOING_ROAR_COUNT, 0)
            target.set_tag(GameTag.ECHOING_ROAR_COUNT, current + 1)
            existing = target._script_overrides.get("end_of_turn")
            if existing is not _echoing_roar_end_of_turn:
                target._echoing_roar_previous_end_of_turn = existing
            target._script_overrides["end_of_turn"] = _echoing_roar_end_of_turn
            target.set_tag(GameTag.END_OF_TURN, True)
            return None

        return TargetedAction(filter_fn, action_factory, label="Grant Echoing Roar")


class _CryFoul(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        opponent_board = [
            m for m in getattr(self.player, "last_opponent_board", [])
            if m.get_tag(GameTag.CARDTYPE) == CardTypeEnum.MINION
        ]
        if not opponent_board:
            return
        chosen = game.rng.choice(opponent_board)
        card_id = chosen.get_tag(GameTag.CARD_ID)
        if card_id:
            game.queue_action(AddToHand(self.player, card_id), source=source)


class CryFoulScript:
    """Get a plain copy of a random minion from your last opponent's warband."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _CryFoul(source.controller)


class GemDayScript:
    """Choose One - your Blood Gems give an extra +1 Attack or +1 Health this game."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return ChooseOne([
            ("Blood Gems give +1 Attack", ImproveBloodGem(source.controller, atk_bonus=1)),
            ("Blood Gems give +1 Health", ImproveBloodGem(source.controller, health_bonus=1)),
        ])


class _RaptorsRevengeDeath(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player
        self.counter = 0
        self.listener = None

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        self.counter += 1
        if self.counter < 4:
            return
        self.counter = 0
        game.queue_action(GetRandomMinion(self.player, race=Race.BEAST), source=source)


class _ExpireRaptorsRevenge(Action):
    def __init__(self, death_action: _RaptorsRevengeDeath):
        super().__init__()
        self.death_action = death_action

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.death_action.listener is not None:
            game.unregister_listener(source, self.death_action.listener)


class RaptorsRevengeScript:
    """Avenge (4): Get a random Beast. Lasts 1 turn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import COMBAT_END, DEATH, EventListener

        death_action = _RaptorsRevengeDeath(source.controller)
        death_listener = EventListener(
            DEATH,
            action=death_action,
            condition=lambda dead, *args: (
                game.in_combat
                and getattr(dead, "controller", None) is source.controller
            ),
        )
        death_action.listener = death_listener
        game.register_listener(source, death_listener)
        game.register_listener(source, EventListener(
            COMBAT_END,
            action=_ExpireRaptorsRevenge(death_action),
            once=True,
        ))
        return None


class _OfferTrinketsForPurchase(Action):
    def __init__(self, player: Player, trinket_slot: GameTag):
        super().__init__()
        self.player = player
        self.trinket_slot = trinket_slot

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.player.has_tag(self.trinket_slot) or self.player._pending_trinket_offers:
            return

        game._load_trinket_type_pools()
        allowed_ids = (
            game._trinket_lesser_ids
            if self.trinket_slot == GameTag.TRINKET_1
            else game._trinket_greater_ids
        )
        if not allowed_ids:
            return

        index = game._get_trinket_tribe_index(game.card_db)
        dominant = game._detect_dominant_tribe(self.player)
        tribe_pool = [
            cid for cid in index.get(dominant, [])
            if cid in allowed_ids
        ] if dominant else []
        neutral_pool = [
            cid for cid in index.get(None, [])
            if cid in allowed_ids
        ]
        all_pool = [
            cid for cid, data in game.card_db._cards.items()
            if data.cardtype == CardTypeEnum.TRINKET and cid in allowed_ids
        ]

        offered = []
        if tribe_pool:
            offered.extend(game.rng.sample(tribe_pool, min(3, len(tribe_pool))))
        needed = 4 - len(offered)
        neutral_remaining = [cid for cid in neutral_pool if cid not in offered]
        if needed > 0 and neutral_remaining:
            offered.extend(game.rng.sample(neutral_remaining, min(needed, len(neutral_remaining))))
        needed = 4 - len(offered)
        all_remaining = [cid for cid in all_pool if cid not in offered]
        if needed > 0 and all_remaining:
            offered.extend(game.rng.sample(all_remaining, min(needed, len(all_remaining))))

        if not offered:
            return
        self.player._pending_trinket_offers = offered
        self.player._pending_trinket_slot = self.trinket_slot
        game.broadcast("TRINKETS_OFFERED", self.player, offered)


class LesserTrinketSpellScript:
    """Choose from 4 Lesser Trinkets to buy."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _OfferTrinketsForPurchase(source.controller, GameTag.TRINKET_1)


class GreaterTrinketSpellScript:
    """Choose from 4 Greater Trinkets to buy."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _OfferTrinketsForPurchase(source.controller, GameTag.TRINKET_2)


# ── Timewarp/generated Tavern spell scripts ────────────────────────────────

def _queue_result(game: Game, action_source: BaseEntity, result) -> None:
    if result is None:
        return
    if isinstance(result, (list, tuple)):
        for action in result:
            game.queue_action(action, source=action_source)
    else:
        game.queue_action(result, source=action_source)


def _pool_minion_ids(
    game: Game,
    min_tier: Optional[int] = None,
    max_tier: Optional[int] = None,
    race: Optional[Race] = None,
    requires_tag: Optional[GameTag] = None,
) -> list[str]:
    ids = []
    for cid, data in game.card_db._cards.items():
        if data.cardtype != CardTypeEnum.MINION:
            continue
        if not _is_poolish_minion(cid, data):
            continue
        if min_tier is not None and data.tech_level < min_tier:
            continue
        if max_tier is not None and data.tech_level > max_tier:
            continue
        if race is not None and data.race not in (race, Race.ALL):
            continue
        if requires_tag is not None and not data.tags.get(requires_tag, False):
            continue
        ids.append(cid)
    return ids


def _make_minion_golden(minion) -> None:
    if minion is None or minion.is_golden:
        return
    minion.set_tag(GameTag.GOLDEN, True)
    minion.set_tag(GameTag.BASE_ATK, minion.get_tag(GameTag.BASE_ATK, 0) * 2)
    minion.set_tag(GameTag.BASE_HEALTH, minion.get_tag(GameTag.BASE_HEALTH, 1) * 2)
    minion.health = minion.max_health


def _set_minion_stats(minion, atk: int, health: int) -> None:
    minion.clear_buffs()
    minion.set_tag(GameTag.BASE_ATK, atk)
    minion.set_tag(GameTag.BASE_HEALTH, health)
    minion.health = health


class TimeSnapScript:
    """Discover a 1-Cost minion from the Major Timewarp."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverTimewarpCard(
            source.controller,
            "major",
            cost=1,
            cardtypes=(CardTypeEnum.MINION,),
        )


class ExitTimewarpedTavernScript:
    """Casts When Bought: save current Chronum for the next Timewarp."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return SaveChronumForNextTimewarp(source.controller)


class TimewarpedInvestmentScript:
    """Casts When Bought: gain 1 extra Chronum at the next Timewarp."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return GainNextTimewarpChronum(source.controller, 1)


class TimewarpedBeanstalkScript:
    """Discover a 1-Cost card from the Major Timewarp, locked for 1 turn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverTimewarpCard(
            source.controller,
            "major",
            cost=1,
            cardtypes=(CardTypeEnum.MINION, CardTypeEnum.SPELL),
            lock_turns=1,
        )


class TimewarpedScrollScript:
    """Each turn in hand, transform into a random 2-Cost Minor Timewarp card."""

    @staticmethod
    def start_of_turn(source: BaseEntity, game: Game) -> Action:
        return TransformHandCardIntoTimewarp(
            source,
            "minor",
            cost=2,
            cardtypes=(CardTypeEnum.MINION, CardTypeEnum.SPELL),
        )


class TimewarpedMasterThiefScript:
    """Discover a minion from the previous-game warband, preserving stats/keywords."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverPreviousWarbandMinion(source.controller, preserve_stats=True)


class TimewarpedRevelationScript:
    """Discover a 1-Cost and 2-Cost minion from the Minor Timewarp."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverTimewarpCard(
            source.controller,
            "minor",
            cost=1,
            cardtypes=(CardTypeEnum.MINION,),
            followup=DiscoverTimewarpCard(
                source.controller,
                "minor",
                cost=2,
                cardtypes=(CardTypeEnum.MINION,),
            ),
        )


class TimewarpedThiefScript:
    """Discover a previous-game warband minion and set it to 20/20."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return DiscoverPreviousWarbandMinion(
            source.controller,
            preserve_stats=False,
            fixed_stats=(20, 20),
        )


class _HandOfDeiosStartOfCombat(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if target is not self.player:
            return
        for attr in ("battlecry", "deathrattle", "rally"):
            candidates = []
            for minion in self.player.get_board_minions():
                result = getattr(minion, attr)
                if result:
                    candidates.append((minion, result))
            if candidates:
                minion, result = game.rng.choice(candidates)
                _queue_result(game, minion, result)


class HandOfDeiosScript:
    """Start of Combat: trigger a random friendly Battlecry, Deathrattle, and Rally."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, START_OF_COMBAT

        game.register_listener(source, EventListener(
            START_OF_COMBAT,
            action=_HandOfDeiosStartOfCombat(source.controller),
            condition=lambda player: player is source.controller,
            once=True,
        ))
        return None


_SECONDARY_HERO_POWER_BY_SPELL = {
    "BG34_HeroPowerSpell_003": "TB_BaconShop_HP_086",
    "BG34_HeroPowerSpell_005": "TB_BaconShop_HP_047",
    "BG34_HeroPowerSpell_006": "TB_BaconShop_HP_010",
    "BG34_HeroPowerSpell_008": "TB_BaconShop_HP_022",
    "BG34_HeroPowerSpell_009": "BG25_HERO_103p",
    "BG34_HeroPowerSpell_010": "TB_BaconShop_HP_024",
    "BG34_HeroPowerSpell_012": "TB_BaconShop_HP_102",
    "BG34_HeroPowerSpell_015": "BG20_HERO_242p",
    "BG34_HeroPowerSpell_016": "TB_BaconShop_HP_056",
    "BG34_HeroPowerSpell_017": "BG23_HERO_306p",
    "BG34_HeroPowerSpell_018": "BG22_HERO_000p_Alt",
    "BG34_HeroPowerSpell_022": "TB_BaconShop_HP_085t",
}


class _GrantSecondaryHeroPower(Action):
    def __init__(self, player: Player, hero_power_id: str):
        super().__init__()
        self.player = player
        self.hero_power_id = hero_power_id

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        hp_data = game.card_db.get(self.hero_power_id)
        if hp_data is None:
            return
        cost = hp_data.tags.get(GameTag.HERO_POWER_COST, hp_data.tags.get(GameTag.COST, 0))
        self.player.set_tag(GameTag.SECONDARY_HERO_POWER_ID, self.hero_power_id)
        self.player.set_tag(GameTag.SECONDARY_HERO_POWER_COST, cost or 0)
        self.player.set_tag(GameTag.SECONDARY_HERO_POWER_USED, False)

        on_summon = getattr(hp_data.scripts, "on_summon", None) if hp_data.scripts else None
        if callable(on_summon):
            result = on_summon(self.player, game)
            _queue_result(game, self.player, result)


class PowerOfHeroScript:
    """Make the referenced hero power your second Hero Power."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        spell_id = source.get_tag(GameTag.CARD_ID, "")
        hero_power_id = _SECONDARY_HERO_POWER_BY_SPELL.get(spell_id)
        if not hero_power_id:
            return None
        return _GrantSecondaryHeroPower(source.controller, hero_power_id)


class _CloneAndSummon(Action):
    def __init__(self, player: Player, original: BaseEntity):
        super().__init__()
        self.player = player
        self.original = original

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        clone_action = CloneMinion(self.original)
        clone_action.do(source, game)
        if clone_action.clone is not None:
            game.queue_action(Summon(self.player, clone_action.clone), source=source)


class TimewarpedCloningDeviceScript:
    """Choose a friendly minion. Summon an exact copy of it."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return _CloneAndSummon(source.controller, target)

        return TargetedAction(filter_fn, action_factory, label="Summon exact copy")


class TimewarpedConchScript:
    """Choose a friendly Murloc. Summon an exact copy of it."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead and m.race in (Race.MURLOC, Race.ALL)
            ]

        def action_factory(target):
            return _CloneAndSummon(source.controller, target)

        return TargetedAction(filter_fn, action_factory, label="Summon Murloc copy")


class _AddCardToHand(Action):
    def __init__(self, player: Player, card_id: str):
        super().__init__()
        self.player = player
        self.card_id = card_id

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        game.queue_action(AddToHand(self.player, self.card_id), source=source)


class _EveryThreeTurnsPrize(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player
        self.turns = 0

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        self.turns += 1
        if self.turns % 3 == 0:
            game.queue_action(DiscoverPrize(self.player), source=source)


class TimewarpedBigWinnerScript:
    """Discover a Darkmoon Prize. Repeat at the start of every three turns."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, TURN_BEGIN

        game.register_listener(source, EventListener(
            TURN_BEGIN,
            action=_EveryThreeTurnsPrize(source.controller),
        ))
        return DiscoverPrize(source.controller)


class TimewarpedTraineeScript:
    """Get a random minion each from Tiers 1, 2, and 3."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return [
            GetRandomMinion(source.controller, min_tier=tier, max_tier=tier)
            for tier in (1, 2, 3)
        ]


def _register_turn_begin_card(source: BaseEntity, game: Game, card_id: str) -> None:
    from hsrl.core.events import EventListener, TURN_BEGIN

    game.register_listener(source, EventListener(
        TURN_BEGIN,
        action=_AddCardToHand(source.controller, card_id),
    ))


class TimewarpedRingScript:
    """Get a Shiny Ring. Repeat at the start of each turn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        _register_turn_begin_card(source, game, "BG28_168")
        return AddToHand(source.controller, "BG28_168")


class TimewarpedLassoScript:
    """Get an Enchanted Lasso. Repeat at the start of each turn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        _register_turn_begin_card(source, game, "BG28_512")
        return AddToHand(source.controller, "BG28_512")


class TimewarpedEvolvingTavernScript:
    """Get an Evolving Tavern. Repeat at the start of each turn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        _register_turn_begin_card(source, game, "BGS_Treasures_006")
        return AddToHand(source.controller, "BGS_Treasures_006")


class _CastThemApplesOnRefresh(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if target is not self.player:
            return
        game.queue_action(CastGeneratedTavernSpell(self.player, "BG28_966"), source=source)


class TimewarpedApplesScript:
    """After the Tavern is Refreshed this game, cast Them Apples."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        from hsrl.core.events import EventListener, TAVERN_REFRESH

        game.register_listener(source, EventListener(
            TAVERN_REFRESH,
            action=_CastThemApplesOnRefresh(source.controller),
            condition=lambda player: player is source.controller,
        ))
        return None


class _DiscoverGoldenTier7(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if len(self.player.hand) >= MAX_HAND_SIZE:
            return
        candidates = _pool_minion_ids(game, min_tier=7, max_tier=7)
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            minion = game.create_minion(chosen_id)
            if minion is None:
                return None
            _make_minion_golden(minion)
            if not game.add_to_hand(self.player, minion):
                return None
            game.broadcast("DISCOVER", self.player, chosen_id)
            return None

        game._pending_choice = PendingChoice(
            "minion",
            options,
            source,
            self.player,
            _on_choice,
        )


class TimewarpedSecrecyScript:
    """Discover a Golden Tier 7 minion."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _DiscoverGoldenTier7(source.controller)


class _BuffThenDoubleStats(Action):
    def __init__(self, target: BaseEntity, atk: int, health: int):
        super().__init__()
        self.target = target
        self.atk = atk
        self.health = health

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.target.dead:
            return
        Buff(self.target, atk=self.atk, health=self.health).do(source, game)
        Buff(self.target, atk=self.target.atk, health=self.target.max_health).do(source, game)


class TimewarpedRatInCageScript:
    """Give a minion +2/+2, then double its stats."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [
                m for m in source.controller.board
                if not m.dead
            ] + [
                m for m in source.controller.tavern
                if m.get_tag(GameTag.CARDTYPE) == CardTypeEnum.MINION and not m.dead
            ]

        def action_factory(target):
            return _BuffThenDoubleStats(target, 2, 2)

        return TargetedAction(filter_fn, action_factory, label="+2/+2 then double")


class TheBouncerScript:
    """Give a friendly minion +6/+6 and Taunt."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return [Buff(target, atk=6, health=6), GainKeyword(target, GameTag.TAUNT)]

        return TargetedAction(filter_fn, action_factory, label="+6/+6 and Taunt")


class _FillHandWithCard(Action):
    def __init__(self, player: Player, card_id: str):
        super().__init__()
        self.player = player
        self.card_id = card_id

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        slots = MAX_HAND_SIZE - len(self.player.hand)
        for _ in range(slots):
            game.queue_action(AddToHand(self.player, self.card_id), source=source)


class TimewarpedBananasScript:
    """Fill your hand with Tavern Dish Bananas. Tavern spells give +3/+3 extra."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return [
            _FillHandWithCard(source.controller, "BG28_897"),
            ImproveTavernSpellBuff(source.controller, atk_bonus=3, health_bonus=3),
        ]


class _EnableAlwaysSevenTavern(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        self.player.set_tag(GameTag.ALWAYS_7_TAVERN_CARDS, True)
        game.queue_action(BuffTavern(self.player, atk=2, health=2), source=source)


class TimewarpedNewRecruitScript:
    """Give minions in the Tavern +2/+2 this game. The Tavern always has 7 cards."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _EnableAlwaysSevenTavern(source.controller)


class _DiscoverMinionsRepeated(Action):
    def __init__(self, player: Player, count: int, min_tier: int, max_tier: int):
        super().__init__()
        self.player = player
        self.count = count
        self.min_tier = min_tier
        self.max_tier = max_tier

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.count <= 0 or len(self.player.hand) >= MAX_HAND_SIZE:
            return
        candidates = _pool_minion_ids(game, min_tier=self.min_tier, max_tier=self.max_tier)
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            minion = game.create_minion(chosen_id)
            if minion is None:
                return None
            if not game.add_to_hand(self.player, minion):
                return None
            game.broadcast("DISCOVER", self.player, chosen_id)
            remaining = self.count - 1
            if remaining > 0:
                return _DiscoverMinionsRepeated(
                    self.player,
                    remaining,
                    self.min_tier,
                    self.max_tier,
                )
            return None

        game._pending_choice = PendingChoice(
            "minion",
            options,
            source,
            self.player,
            _on_choice,
        )


class TimewarpedRitualScript:
    """Discover two Tier 7 minions."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _DiscoverMinionsRepeated(source.controller, count=2, min_tier=7, max_tier=7)


class TimewarpedOnTheHouseScript:
    """Discover 3 minions from your Tavern Tier."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        tier = source.controller.tavern_tier
        return _DiscoverMinionsRepeated(source.controller, count=3, min_tier=tier, max_tier=tier)


class _StealAllTavernMinionsAndRefresh(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        stolen = [
            card for card in list(self.player.tavern)
            if card.get_tag(GameTag.CARDTYPE) == CardTypeEnum.MINION
        ]
        for minion in stolen:
            if len(self.player.hand) >= MAX_HAND_SIZE:
                break
            self.player.tavern.remove(minion)
            game.add_to_hand(self.player, minion)
        game.refresh_tavern(self.player)


class TimewarpedEnchantedLassoScript:
    """Steal all minions from the Tavern, then Refresh it."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _StealAllTavernMinionsAndRefresh(source.controller)


class _IncreaseMaxGoldAndGain(Action):
    def __init__(self, player: Player, amount: int):
        super().__init__()
        self.player = player
        self.amount = amount

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        bonus = self.player.get_tag(GameTag.MAX_GOLD_BONUS, 0)
        self.player.set_tag(GameTag.MAX_GOLD_BONUS, bonus + self.amount)
        self.player.set_tag(GameTag.MAX_GOLD, self.player.get_tag(GameTag.MAX_GOLD, 0) + self.amount)
        game.queue_action(GainGold(self.player, self.amount), source=source)


class TimewarpedStrikeOilScript:
    """Increase your maximum Gold by 4. Gain 4 Gold."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _IncreaseMaxGoldAndGain(source.controller, 4)


class TimewarpedArmorStashScript(GainArmorScript):
    """Casts When Bought. Gain 10 Armor."""
    amount = 10


class _DiscoverDeathrattleReborn(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if len(self.player.hand) >= MAX_HAND_SIZE:
            return
        candidates = _pool_minion_ids(game, min_tier=5, requires_tag=GameTag.DEATHRATTLE)
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            minion = game.create_minion(chosen_id)
            if minion is None:
                return None
            minion.set_tag(GameTag.REBORN, True)
            if not game.add_to_hand(self.player, minion):
                return None
            game.broadcast("DISCOVER", self.player, chosen_id)
            return None

        game._pending_choice = PendingChoice("minion", options, source, self.player, _on_choice)


class TimewarpedCorpseScript:
    """Discover a Deathrattle minion from Tier 5 or higher. Give it Reborn."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _DiscoverDeathrattleReborn(source.controller)


class _DiscoverTransformTier6SetStats(Action):
    def __init__(self, player: Player, target_minion: BaseEntity):
        super().__init__()
        self.player = player
        self.target_minion = target_minion

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if self.target_minion.dead or self.target_minion not in self.player.board:
            return
        candidates = _pool_minion_ids(game, min_tier=6, max_tier=6)
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            if self.target_minion not in self.player.board:
                return None
            position = self.player.board.index(self.target_minion)
            Transform(self.target_minion, chosen_id).do(source, game)
            if position < len(self.player.board):
                transformed = self.player.board[position]
                _set_minion_stats(transformed, 30, 30)
            return None

        game._pending_choice = PendingChoice(
            "minion",
            options,
            source,
            self.player,
            _on_choice,
            requires_hand_space=False,
        )


class TimewarpedEvolutionScript:
    """Choose a minion. Discover a Tier 6 minion to transform it into. Set stats to 30/30."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            return _DiscoverTransformTier6SetStats(source.controller, target)

        return TargetedAction(filter_fn, action_factory, label="Transform into 30/30 Tier 6")


class TimewarpedChefChoiceScript:
    """Choose a minion. Get a random minion of the same type from Tiers 4, 5, and 6."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        def filter_fn():
            return [m for m in source.controller.board if not m.dead]

        def action_factory(target):
            race = None if target.race in (Race.ALL, Race.NONE, Race.INVALID) else target.race
            return [
                GetRandomMinion(source.controller, race=race, min_tier=tier, max_tier=tier)
                for tier in (4, 5, 6)
            ]

        return TargetedAction(filter_fn, action_factory, label="Get same-type minions")


class _FillHandWithRandomSpellcraft(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        candidates = [
            cid for cid, data in game.card_db._cards.items()
            if (
                data.cardtype == CardTypeEnum.SPELL
                and not cid.startswith("EXAMPLE_")
                and data.tags.get(GameTag.SPELLCRAFT)
            )
        ]
        if not candidates:
            return
        slots = MAX_HAND_SIZE - len(self.player.hand)
        for _ in range(slots):
            game.queue_action(AddToHand(self.player, game.rng.choice(candidates)), source=source)


class TimewarpedSpecialScript:
    """Fill your hand with random Spellcraft spells."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _FillHandWithRandomSpellcraft(source.controller)


class _DiscoverChooseOneBoth(Action):
    def __init__(self, player: Player):
        super().__init__()
        self.player = player

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if len(self.player.hand) >= MAX_HAND_SIZE:
            return
        candidates = [
            cid for cid, data in game.card_db._cards.items()
            if (
                data.cardtype in (CardTypeEnum.MINION, CardTypeEnum.SPELL)
                and data.scripts is not None
                and "Choose One" in (data.text or "")
                and not cid.startswith("EXAMPLE_")
            )
        ]
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            data = game.card_db.get(chosen_id)
            if data is None:
                return None
            if data.cardtype == CardTypeEnum.SPELL:
                entity = game.create_spell(chosen_id)
            else:
                entity = game.create_minion(chosen_id)
            if entity is None:
                return None
            entity.set_tag(GameTag.CHOOSE_ONE_BOTH, True)
            if not game.add_to_hand(
                self.player,
                entity,
                check_triple=data.cardtype == CardTypeEnum.MINION,
            ):
                return None
            game.broadcast("DISCOVER", self.player, chosen_id)
            return None

        game._pending_choice = PendingChoice("choose_one", options, source, self.player, _on_choice)


class FandralsFortuneScript:
    """Discover a Choose One card. It has both effects combined."""

    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _DiscoverChooseOneBoth(source.controller)


# ── Battlecruiser upgrade spells ────────────────────────────────────────────

_BATTLECRUISER_IDS = ("BG31_HERO_801pt", "BG31_HERO_801pt_G")

_BATTLECRUISER_ATTACK_VALUES = {
    "BG31_HERO_801pta": 6,
    "BG31_HERO_801pta2": 8,
    "BG31_HERO_801pta3": 11,
    "BG31_HERO_801pta4": 15,
    "BG31_HERO_801pta5": 20,
    "BG31_HERO_801pta6": 28,
    "BG31_HERO_801pta7": 40,
}

_BATTLECRUISER_HEALTH_VALUES = {
    "BG31_HERO_801ptb": 6,
    "BG31_HERO_801ptb2": 8,
    "BG31_HERO_801ptb3": 11,
    "BG31_HERO_801ptb4": 15,
    "BG31_HERO_801ptb5": 20,
    "BG31_HERO_801ptb6": 28,
    "BG31_HERO_801ptb7": 40,
}

_BATTLECRUISER_YAMATO_VALUES = {
    "BG31_HERO_801ptc": 3,
    "BG31_HERO_801ptc2": 6,
    "BG31_HERO_801ptc3": 9,
    "BG31_HERO_801ptc4": 18,
    "BG31_HERO_801ptc5": 24,
    "BG31_HERO_801ptc6": 30,
    "BG31_HERO_801ptc7": 40,
}

_BATTLECRUISER_RALLY_VALUES = {
    "BG31_HERO_801ptd": 2,
    "BG31_HERO_801ptd2": 3,
    "BG31_HERO_801ptd3": 4,
    "BG31_HERO_801ptd4": 5,
    "BG31_HERO_801ptd5": 6,
    "BG31_HERO_801ptd6": 8,
    "BG31_HERO_801ptd7": 10,
}

_BATTLECRUISER_CADUCEUS_VALUES = {
    "BG31_HERO_801pte": 1,
    "BG31_HERO_801pte2": 2,
    "BG31_HERO_801pte3": 4,
    "BG31_HERO_801pte4": 7,
    "BG31_HERO_801pte5": 10,
    "BG31_HERO_801pte6": 15,
    "BG31_HERO_801pte7": 25,
}

_BATTLECRUISER_FREE_IDS = (
    "BG31_HERO_801ptf",
    "BG31_HERO_801ptf2",
    "BG31_HERO_801ptf3",
    "BG31_HERO_801ptf4",
)

_BATTLECRUISER_MAGNETIC_IDS = (
    "BG31_HERO_801pth",
    "BG31_HERO_801pth2",
    "BG31_HERO_801pth3",
)

_BATTLECRUISER_DOUBLE_YAMATO_IDS = (
    "BG31_HERO_801pti",
    "BG31_HERO_801pti2",
)

_BATTLECRUISER_REBORN_IDS = (
    "BG31_HERO_801ptj",
    "BG31_HERO_801ptj2",
)

_BATTLECRUISER_UPGRADE_IDS = tuple(
    sorted(
        set(_BATTLECRUISER_ATTACK_VALUES)
        | set(_BATTLECRUISER_HEALTH_VALUES)
        | set(_BATTLECRUISER_YAMATO_VALUES)
        | set(_BATTLECRUISER_RALLY_VALUES)
        | set(_BATTLECRUISER_CADUCEUS_VALUES)
        | set(_BATTLECRUISER_FREE_IDS)
        | set(_BATTLECRUISER_MAGNETIC_IDS)
        | set(_BATTLECRUISER_DOUBLE_YAMATO_IDS)
        | set(_BATTLECRUISER_REBORN_IDS)
    )
)


def _battlecruisers(player: Player) -> list:
    return [
        m for m in player.board
        if not m.dead and m.get_tag(GameTag.CARD_ID, "") in _BATTLECRUISER_IDS
    ]


def _first_battlecruiser(player: Player):
    cruisers = _battlecruisers(player)
    return cruisers[0] if cruisers else None


def _append_battlecruiser_value(minion, tag: GameTag, value: int) -> None:
    values = list(minion.get_tag(tag, []))
    values.append(value)
    minion.set_tag(tag, values)


class _BattlecruiserYamatoHit(Action):
    def __init__(self, damage: int):
        super().__init__()
        self.damage = damage

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if source is None or source.dead or source.controller is None:
            return
        enemies = game.get_targetable_enemies(source.controller)
        if not enemies:
            return
        victim = max(enemies, key=lambda m: m.health)
        game.queue_action(Hit(victim, self.damage, source=source))


def _battlecruiser_start_of_combat(source: BaseEntity, game: Game):
    values = list(source.get_tag(GameTag.BATTLECRUISER_YAMATO_DAMAGE_VALUES, []))
    if not values:
        return None
    repeat = 2 if source.get_tag(GameTag.BATTLECRUISER_YAMATO_DOUBLE, False) else 1
    return [_BattlecruiserYamatoHit(value) for _ in range(repeat) for value in values]


class _BattlecruiserRally(Action):
    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if source is None or source.dead or source.controller is None:
            return
        values = list(source.get_tag(GameTag.BATTLECRUISER_RALLY_ATTACK_VALUES, []))
        for value in values:
            for minion in source.controller.get_board_minions():
                if minion is not source and not minion.dead:
                    game.queue_action(Buff(minion, atk=value), source=source)


def _battlecruiser_rally(source: BaseEntity, game: Game):
    if not source.get_tag(GameTag.BATTLECRUISER_RALLY_ATTACK_VALUES, []):
        return None
    return _BattlecruiserRally()


class _BattlecruiserCaduceus(Action):
    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        if source is None or source.controller is None:
            return
        values = list(source.get_tag(GameTag.BATTLECRUISER_CADUCEUS_VALUES, []))
        living = [m for m in source.controller.board if not m.dead and m is not source]
        if not living:
            return
        target_minion = living[0]
        for value in values:
            game.queue_action(Buff(target_minion, atk=value, health=value), source=source)


def _battlecruiser_deathrattle(source: BaseEntity, game: Game):
    if not source.get_tag(GameTag.BATTLECRUISER_CADUCEUS_VALUES, []):
        return None
    return _BattlecruiserCaduceus()


def _battlecruiser_end_of_turn(source: BaseEntity, game: Game):
    count = source.get_tag(GameTag.BATTLECRUISER_MAGNETIC_EOT_COUNT, 0)
    if count <= 0 or source.controller is None:
        return None
    from hsrl.core.card_db import CARDS
    candidates = [
        cid for cid, data in CARDS._cards.items()
        if (data.cardtype == CardTypeEnum.MINION
            and data.race in (Race.MECH, Race.ALL)
            and data.tags.get(GameTag.MAGNETIC)
            and not cid.startswith("EXAMPLE_"))
    ]
    if not candidates:
        return None
    return [AddToHand(source.controller, game.rng.choice(candidates)) for _ in range(count)]


class _ApplyBattlecruiserUpgrade(Action):
    def __init__(self, card_id: str):
        super().__init__()
        self.card_id = card_id

    def do(self, source: BaseEntity, game: Game, target=None) -> None:
        player = getattr(source, "controller", None)
        if player is None:
            return
        cruiser = _first_battlecruiser(player)
        if cruiser is None:
            return

        if self.card_id in _BATTLECRUISER_ATTACK_VALUES:
            game.queue_action(
                Buff(cruiser, atk=_BATTLECRUISER_ATTACK_VALUES[self.card_id]),
                source=source,
            )
        elif self.card_id in _BATTLECRUISER_HEALTH_VALUES:
            game.queue_action(
                Buff(cruiser, health=_BATTLECRUISER_HEALTH_VALUES[self.card_id]),
                source=source,
            )
        elif self.card_id in _BATTLECRUISER_YAMATO_VALUES:
            _append_battlecruiser_value(
                cruiser,
                GameTag.BATTLECRUISER_YAMATO_DAMAGE_VALUES,
                _BATTLECRUISER_YAMATO_VALUES[self.card_id],
            )
            cruiser.set_tag(GameTag.START_OF_COMBAT, True)
            cruiser._script_overrides["start_of_combat"] = _battlecruiser_start_of_combat
        elif self.card_id in _BATTLECRUISER_RALLY_VALUES:
            _append_battlecruiser_value(
                cruiser,
                GameTag.BATTLECRUISER_RALLY_ATTACK_VALUES,
                _BATTLECRUISER_RALLY_VALUES[self.card_id],
            )
            cruiser.set_tag(GameTag.RALLY, True)
            cruiser._script_overrides["rally"] = _battlecruiser_rally
        elif self.card_id in _BATTLECRUISER_CADUCEUS_VALUES:
            _append_battlecruiser_value(
                cruiser,
                GameTag.BATTLECRUISER_CADUCEUS_VALUES,
                _BATTLECRUISER_CADUCEUS_VALUES[self.card_id],
            )
            cruiser.set_tag(GameTag.DEATHRATTLE, True)
            cruiser._script_overrides["deathrattle"] = _battlecruiser_deathrattle
        elif self.card_id in _BATTLECRUISER_FREE_IDS:
            current = cruiser.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_PER_TURN, 0)
            cruiser.set_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_PER_TURN, current + 1)
        elif self.card_id in _BATTLECRUISER_MAGNETIC_IDS:
            current = cruiser.get_tag(GameTag.BATTLECRUISER_MAGNETIC_EOT_COUNT, 0)
            cruiser.set_tag(GameTag.BATTLECRUISER_MAGNETIC_EOT_COUNT, current + 1)
            cruiser.set_tag(GameTag.END_OF_TURN, True)
            cruiser._script_overrides["end_of_turn"] = _battlecruiser_end_of_turn
        elif self.card_id in _BATTLECRUISER_DOUBLE_YAMATO_IDS:
            cruiser.set_tag(GameTag.BATTLECRUISER_YAMATO_DOUBLE, True)
        elif self.card_id in _BATTLECRUISER_REBORN_IDS:
            cruiser.set_tag(GameTag.REBORN_WITH_ENCHANTMENTS, True)
            game.queue_action(GainKeyword(cruiser, GameTag.REBORN), source=source)


class BattlecruiserUpgradeSpellScript:
    @staticmethod
    def on_play(source: BaseEntity, game: Game) -> Action:
        return _ApplyBattlecruiserUpgrade(source.get_tag(GameTag.CARD_ID, ""))


SPELL_SCRIPT_REGISTRY: dict = {
    # ── Tier 1 ──
    "BG28_503": FortifyScript,              # Fortify: +1/+1
    "BG28_504": RecruitATraineeScript,      # Recruit a Trainee: Get T1
    "BG28_512": StealTavernScript,          # Enchanted Lasso: Steal tavern minion
    "BG28_810": GainGoldScript,             # Tavern Coin: +1 Gold
    "BG28_897": TavernDishBananaScript,     # Tavern Dish Banana: +1/+1 hand
    "BG28_966": TheApplesScript,            # Them Apples: +1/+2
    "BG33_101": ANewSproutScript,           # A New Sprout: Get T1/T2
    "EBG_Spell_014": PointyArrowScript,     # Pointy Arrow: 3 dmg random enemy

    # ── Tier 2 ──
    "BG28_518": ChefsChoiceScript,          # Chef's Choice: Discover
    "BG28_571": HastyExcavationScript,      # Hasty Excavation: Get T2
    "BG28_805": GainGold4,                  # Strike Oil: +4 Gold
    "BG28_827": LeafThroughPagesScript,     # Leaf Through Pages: Discover T1/T2 spell
    "BG34_330": SearchThroughTimeScript,    # Search Through Time: Get random
    "BG35_951": MightOfStormwindScript,     # Might of Stormwind: four random friendlies +2/+1

    # ── Tier 3 ──
    "BG28_168": ShinyRingScript,            # Shiny Ring: Tavern +1/+1
    "BG28_519": FleetingVigorScript,        # Fleeting Vigor: +2/+2
    "BG28_520": TrickyTrousersScript,       # Tricky Trousers: Random keyword
    "BG28_521": PlanarTelescopeScript,      # Planar Telescope: Discover T3/T4 spell
    "BG28_800": GainGold2,                  # Careful Investment: +2 Gold
    "BG28_884": GainGold3,                  # Overconfidence: +3 Gold
    "BG28_886": GainGold2,                  # Staff of Enrichment: +2 Gold
    "BG30_804": RobustEvolutionScript,      # Transform → higher tier, keep stats
    "BG31_243": PortalInAFountainScript,    # Portal in a Fountain: Get T3
    "BG31_881": TimeManagementScript,       # Time Management: Tavern +1/+1
    "BG33_811": HealthyBountyScript,        # Healthy Bounty: +4 Health to 4 friendlies
    "BG33_812": HostileBountyScript,        # Hostile Bounty: +4 Attack to 4 friendlies
    "BG33_813": SelfishBountyScript,        # Selfish Bounty: left-most +6/+6
    "BG33_814": FriendlyBountyScript,       # Friendly Bounty: most common type
    "BG33_815": GainGold2,                  # Wealthy Bounty: Gain 2 Gold
    "BG33_899": MountingAvalancheScript,    # Mounting Avalanche: Sell→leftmost Elemental

    # ── Tier 4 ──
    "BG28_600": ScavengeForPartsScript,     # Scavenge for Parts: Magnetic minion EOT x3
    "BG28_601": CloningConchScript,         # Cloning Conch: Discover copy
    "BG28_602": GuzzleTheGoopScript,        # Guzzle the Goop: Dragons +4 Attack EOT x3
    "BG28_603": BoonOfBeetlesScript,        # Boon of Beetles: Taunt
    "BG28_606": SpitescaleSpecialScript,    # Get 3 random Spellcraft spells
    "BG28_641": ToxicTumbleweedScript,      # Toxic Tumbleweed: SoC summon attacker
    "BG28_698": GemConfiscationScript,      # Gem Confiscation: 2 Blood Gems
    "BG28_812": RitualOfGrowthScript,       # Ritual of Growth: Tavern +1 Tier
    "BG28_825": DefendersRitesScript,       # Defender's Rites: Taunt+DS
    "BG28_845": NaturalBlessingScript,      # Natural Blessing: Random keyword
    "BG28_888": MisplacedTeaSetScript,      # Misplaced Tea Set: Discover spell
    "BG31_819": TemperatureShiftScript,     # Get Fire Baller + Snow Baller
    "BG32_815": ShiftingTideScript,         # Shifting Tide: +1/+1 x2, x4 for Naga
    "BG34_444": EasterlyWindsScript,        # Easterly Winds: Tavern +1/+2
    "BG34_888": TombTurningScript,          # Tomb Turning: Discover Undead
    "BG35_149": DeepwaterClanScript,        # Deepwater Clan: +2/+2 target + Murlocs
    "BG35_910": ConflagrationScript,        # Conflagration: Tavern +2/+0
    "BG35_911": ArcaneAbsorptionScript,     # Arcane Absorption: Discover spell
    "BG35_912": EonarsFavorScript,          # Eonar's Favor: Choose→buff tavern by type
    "BG35_952": BackToBackScript,           # Back to Back: +4/+4 scaling

    # ── Tier 5 ──
    "BG28_500": ArmorStashScript,           # Armor Stash: +5 Armor
    "BG28_612": FluidityScript,             # Fluidity: swap friendly minion with Tavern
    "BG28_573": UpperHandScript,            # Upper Hand: Get higher tier
    "BG28_604": ButcheringScript,           # Destroy Undead → give Undead ATK
    "BG28_607": CorruptedCupcakesScript,    # Corrupted Cupcakes: +3/+2
    "BG28_814": EchoingRoarScript,          # Echoing Roar: grant EOT +2/+2
    "BG28_830": MakeGoldenScript,           # Golden Touch: Make golden
    "BG28_849": SaloonsFinestScript,        # Saloon's Finest: Tavern +2/+2
    "BG28_882": ContractedCorpseScript,     # Contracted Corpse: Discover Undead
    "BG31_242": GainGold5,                  # Bargain Bundle: +5 Gold
    "BG31_244": PortalInACrystalScript,     # Portal in a Crystal: Get T4
    "BG33_817": SanctifyScript,             # Sanctify: +6 atk to DS minions
    "BG34_889": BroodOfNozdormuScript,      # SoC: Double left-most minion's stats
    "BG34_990": WaveOfGoldScript,           # Wave of Gold: +3/+2, golden x2
    "BG35_922": QueensCommandScript,        # Queen's Command: +2/+2, Naga x2
    "BG28_GIL_836": HiredHeadhunterScript,  # Hired Headhunter: Get random
    "EBG_Spell_032": ChannelDevourerScript, # Channel Devourer: Sell→random friendly
    "EBG_Spell_037": TransformFriendlyScript,    # Unmasked Identity: Transform

    # ── Tier 6 ──
    "BG28_169": AzeriteEmpowermentScript,   # Azerite Empowerment: +4/+4
    "BG28_838": PerfectVisionScript,        # Perfect Vision: Discover
    "BG30_800": CryFoulScript,              # Cry Foul: plain copy from last opponent
    "BG30_802": KnockoffWisdomballScript,   # Knockoff Wisdomball: Discover 2 spells
    "BG31_892": FandralsFortuneScript,      # Fandral's Fortune: Choose One has both effects
    "BG31_893": GemDayScript,               # Gem Day: improve Blood Gems
    "BG33_819": RaptorsRevengeScript,       # Raptor's Revenge: Avenge 4 Beast x1 combat
    "EBG_Spell_017": EyesEarthMotherScript, # Eyes of Earth Mother: Golden T≤4
    "EBG_Spell_038": LostStaffOfHamuulScript,    # Lost Staff of Hamuul: Discover spell

    # ── Tier 7 ──
    "BG28_507": SacredGiftScript,           # Sacred Gift: +5/+5
    "BG31_889": SharingIsCaringScript,      # SoC: Summon copy of left-most minion
    "BG31_896": HallowedRitualScript,       # Hallowed Ritual: Discover T7
    "BG34_272": MenagerieTablewareScript,   # Menagerie Tableware: +3/+3 per type
    "BG34_991": HandOfDeiosScript,          # Hand of Deios: SoC trigger Battlecry/DR/Rally

    # ── Token spells ──
    "BG30_117t": EscapeEruptionScript,      # Escape Eruption: Choose One +4 ATK or +4 Health
    "BG35_Anomaly_001t": _NotYetImplementedScript,  # Fly the Flag: choose minion → add copies to pool
    "BG26_502t": DeepBluesScript,           # Deep Blues: +2/+2 temp, self-improving
    "BGS_Treasures_006": RitualOfGrowthScript,  # Evolving Tavern: Tavern +1 Tier

    # ── Patch 35.6.0 — New ──
    "BG34_689": _NotYetImplementedScript,   # Blood Gem Barrage: after refresh → tavern blood gems
    "BG26_813t": MakeGoldenScript,          # The Goldenizer: Make friendly minion Golden
    "BG28_509": BrannsBlessingSpellScript,  # Brann's Blessing: temporary Battlecry doubler
    "BG28_513": RecklessInvestmentScript,   # Reckless Investment: gain 3, lose 2 next turn
    "BG28_609": PlunderSeekerScript,        # Plunder Seeker: steal per Pirate
    "BG28_821": TopOfTheBeanstalkScript,    # Top of the Beanstalk: Discover T6
    "BG28_843": TitusTributeScript,         # Titus' Tribute: temporary Deathrattle doubler
    "BG28_870": JawsOfFateScript,           # Jaws of Fate: spin Yogg wheel
    "BG28_871": BuddyUpScript,              # Buddy Up: Discover Buddy
    "BG28_883": DreamersEmbraceScript,      # Dreamer's Embrace: trigger Battlecry
    "BG28_885": LanternLightSpellScript,    # Lantern Light: stats equal Tier
    "BG28_955": PrimalStaffScript,          # Primal Staff: EoT double this turn
    "BG31_884": TheRoadLessTraveledScript,  # Choose T6 or two T5
    "BG31_886": ForestsBountyScript,        # Choose +12/+12 or board +2/+2
    "BG31_890": BoundlessPotentialScript,   # Discover minion/spell of your Tier
    "BG31_891": MaraudersContractScript,    # Steal Pirate from Tavern
    "BG31_895": BladeOfAmbitionScript,      # Match highest stats
    "BG32_337": SeafoodStewScript,          # Keyword-count buff
    "BG32_814": AlignTheElementsScript,     # Tavern Elementals +3/+3
    "BG33_112": HauntedCarapaceScript,      # Temporary board +3/+1
    "BG33_112t": HauntedCarapaceScript,     # Temporary board +3/+1
    "BG33_248": NimbleWingbeatScript,       # Dragon +Health + Windfury
    "BG33_898": MurkysFishScript,           # Murloc scaling buff
    "BG34_HeroPowerSpell_003": PowerOfHeroScript,  # Power of Al'Akir: second HP
    "BG34_HeroPowerSpell_005": PowerOfHeroScript,  # Power of Elise: second HP
    "BG34_HeroPowerSpell_006": PowerOfHeroScript,  # Power of George: second HP
    "BG34_HeroPowerSpell_008": PowerOfHeroScript,  # Power of Shudderwock: second HP
    "BG34_HeroPowerSpell_009": PowerOfHeroScript,  # Power of Teron: second HP
    "BG34_HeroPowerSpell_010": PowerOfHeroScript,  # Power of the Lich King: second HP
    "BG34_HeroPowerSpell_012": PowerOfHeroScript,  # Power of Zephrys: second HP
    "BG34_HeroPowerSpell_015": PowerOfHeroScript,  # Power of Guff: second HP
    "BG34_HeroPowerSpell_016": PowerOfHeroScript,  # Power of Flurgl: second HP
    "BG34_HeroPowerSpell_017": PowerOfHeroScript,  # Power of Sylvanas: second HP
    "BG34_HeroPowerSpell_018": PowerOfHeroScript,  # Power of Tavish: second HP
    "BG34_HeroPowerSpell_022": PowerOfHeroScript,  # Power of Rakanishu: second HP
    "BG34_270": TimeSnapScript,
    "BG34_BlackMarket_Skip": ExitTimewarpedTavernScript,
    "BG34_Treasure_300": TimewarpedInvestmentScript,
    "BG34_Treasure_301": TimewarpedBeanstalkScript,
    "BG34_Treasure_302": TimewarpedCloningDeviceScript,
    "BG34_Treasure_606": TimewarpedBigWinnerScript,
    "BG34_Treasure_607": TimewarpedTraineeScript,
    "BG34_Treasure_608": TimewarpedRingScript,
    "BG34_Treasure_609": TimewarpedLassoScript,
    "BG34_Treasure_610": TimewarpedScrollScript,
    "BG34_Treasure_620": TimewarpedApplesScript,
    "BG34_Treasure_625": TimewarpedSecrecyScript,
    "BG34_Treasure_900": TimewarpedEvolvingTavernScript,
    "BG34_Treasure_901": EchoingRoarScript,
    "BG34_Treasure_902": TimewarpedMasterThiefScript,
    "BG34_Treasure_903": TimewarpedOnTheHouseScript,
    "BG34_Treasure_905": TimewarpedRatInCageScript,
    "BG34_Treasure_906": TheBouncerScript,
    "BG34_Treasure_912": TimewarpedBananasScript,
    "BG34_Treasure_917": TimewarpedNewRecruitScript,
    "BG34_Treasure_919": TimewarpedRitualScript,
    "BG34_Treasure_930": TimewarpedEnchantedLassoScript,
    "BG34_Treasure_932": TimewarpedStrikeOilScript,
    "BG34_Treasure_933": TimewarpedEvolutionScript,
    "BG34_Treasure_934": TimewarpedArmorStashScript,
    "BG34_Treasure_937": TimewarpedCorpseScript,
    "BG34_Treasure_940": TimewarpedChefChoiceScript,
    "BG34_Treasure_950": TimewarpedSpecialScript,
    "BG34_Treasure_951": TimewarpedConchScript,
    "BG34_Treasure_953": TimewarpedRevelationScript,
    "BG34_Treasure_955": MakeGoldenScript,  # Timewarped Goldenizer
    "BG34_Treasure_966": TimewarpedThiefScript,
    "BG34_Trinket_1st_Spell": LesserTrinketSpellScript,   # Choose Lesser Trinket offer
    "BG34_Trinket_2nd_Spell": GreaterTrinketSpellScript,  # Choose Greater Trinket offer
}

SPELL_SCRIPT_REGISTRY.update({
    card_id: BattlecruiserUpgradeSpellScript
    for card_id in _BATTLECRUISER_UPGRADE_IDS
})
