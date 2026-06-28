//! Load the raw competition config. Upgrade fields inherit the base unit’s
//! values unless explicitly overridden. For example, supports inherit the
//! four-point build cost while walls specify a two-point upgrade.

pub use crate::map::{ARENA, HALF};
use serde_json::Value;
use std::fs::File;
use std::io::BufReader;
use std::path::Path;

// Unit codes used on the wire.
pub const SH_WALL: &str = "FF";
pub const SH_SUPPORT: &str = "EF";
pub const SH_TURRET: &str = "DF";
pub const SH_SCOUT: &str = "PI";
pub const SH_DEMOLISHER: &str = "EI";
pub const SH_INTERCEPTOR: &str = "SI";
pub const SH_REMOVE: &str = "RM";
pub const SH_UPGRADE: &str = "UP";

pub const IDX_WALL: i32 = 0;
pub const IDX_SUPPORT: i32 = 1;
pub const IDX_TURRET: i32 = 2;
pub const IDX_SCOUT: i32 = 3;
pub const IDX_DEMOLISHER: i32 = 4;
pub const IDX_INTERCEPTOR: i32 = 5;
pub const IDX_REMOVE: i32 = 6;
pub const IDX_UPGRADE: i32 = 7;

pub const STRUCTURE_TYPES: [i32; 3] = [IDX_WALL, IDX_SUPPORT, IDX_TURRET];
pub const MOBILE_TYPES: [i32; 3] = [IDX_SCOUT, IDX_DEMOLISHER, IDX_INTERCEPTOR];

/// Structure parameters from `SpawnUnitsSystem.UnitConfig`.
#[derive(Debug, Clone)]
pub struct StructureSpec {
    pub hp: f32,
    pub cost_sp: f32,
    pub refund_pct: f32,
    pub turns_required_to_remove: i32,
    pub attack_range: f32,
    pub attack_damage_walker: f32,
    pub attack_damage_tower: f32,
    pub shield_range: f32,
    pub shield_per_unit: f32,
    pub shield_bonus_per_y: f32,
    pub shield_decay: f32,
}

/// Mobile parameters from `SpawnUnitsSystem.UnitConfig`.
#[derive(Debug, Clone)]
pub struct MobileSpec {
    pub hp: f32,
    pub cost_mp: f32,
    pub attack_range: f32,
    pub attack_damage_walker: f32,
    pub attack_damage_tower: f32,
    pub speed: f32,
    pub self_destruct_range: f32,
    pub self_destruct_damage_walker: f32,
    pub self_destruct_damage_tower: f32,
    pub self_destruct_steps_required: i32,
    pub breach_damage: f32,
    pub metal_for_breach: f32,
}

/// Resource rules from `ResourcesComponent.java` and `game-configs.json`.
#[derive(Debug, Clone)]
pub struct Resources {
    pub starting_hp: f32,
    pub starting_sp: f32,
    pub starting_mp: f32,
    /// Fraction of MP lost each round before income.
    pub mp_decay_per_round: f32,
    /// Base MP income per round (`bitsPerRound`).
    pub mp_income_per_round: f32,
    /// Base SP income per round (`coresPerRound`).
    pub sp_income_per_round: f32,
    /// Hard cap on MP (`maxBits`).
    pub mp_cap: f32,
    /// Rounds per ramp increment (`turnIntervalForBitSchedule`).
    pub bit_ramp_interval: i32,
    pub bit_ramp_cap_growth: f32,
    pub round_start_bit_ramp: i32,
    /// Additional MP added per round as ramp applies (`bitGrowthRate`).
    pub bit_growth_rate: f32,
    /// Legacy damage reward. Defaults to 1.0 when omitted.
    pub cores_for_player_damage: f32,
}

/// Unit specs and resources derived from the match configuration.
#[derive(Debug, Clone)]
pub struct SimConfig {
    pub wall_base: StructureSpec,
    pub wall_upg: StructureSpec,
    pub support_base: StructureSpec,
    pub support_upg: StructureSpec,
    pub turret_base: StructureSpec,
    pub turret_upg: StructureSpec,
    pub scout: MobileSpec,
    pub demolisher: MobileSpec,
    pub interceptor: MobileSpec,
    pub resources: Resources,
}

/// Look up the upgrade first. Null or omitted values inherit the base field.
/// The engine reads numbers as doubles and truncates integral counts.
fn structure_spec(unit: &Value, upgraded: bool) -> StructureSpec {
    let field = |key: &str| {
        let override_value = upgraded.then(|| unit["upgrade"][key].as_f64()).flatten();
        override_value
            .or_else(|| unit[key].as_f64())
            .unwrap_or_default()
    };
    StructureSpec {
        hp: field("startHealth") as f32,
        cost_sp: field("cost1") as f32,
        refund_pct: field("refundPercentage") as f32,
        turns_required_to_remove: field("turnsRequiredToRemove") as i32,
        attack_range: field("attackRange") as f32,
        attack_damage_walker: field("attackDamageWalker") as f32,
        attack_damage_tower: field("attackDamageTower") as f32,
        shield_range: field("shieldRange") as f32,
        shield_per_unit: field("shieldPerUnit") as f32,
        shield_bonus_per_y: field("shieldBonusPerY") as f32,
        shield_decay: field("shieldDecay") as f32,
    }
}

fn mobile_spec(unit: &Value) -> MobileSpec {
    let field = |key: &str| unit[key].as_f64().unwrap_or_default();
    MobileSpec {
        hp: field("startHealth") as f32,
        cost_mp: field("cost2") as f32,
        attack_range: field("attackRange") as f32,
        attack_damage_walker: field("attackDamageWalker") as f32,
        attack_damage_tower: field("attackDamageTower") as f32,
        speed: field("speed") as f32,
        self_destruct_range: field("selfDestructRange") as f32,
        self_destruct_damage_walker: field("selfDestructDamageWalker") as f32,
        self_destruct_damage_tower: field("selfDestructDamageTower") as f32,
        self_destruct_steps_required: field("selfDestructStepsRequired") as i32,
        breach_damage: field("playerBreachDamage") as f32,
        metal_for_breach: field("metalForBreach") as f32,
    }
}

/// Load error for [`SimConfig::load`].
#[derive(Debug)]
pub enum ConfigError {
    Io(std::io::Error),
    Json(serde_json::Error),
    MissingKey(&'static str),
    MissingShorthand(&'static str),
    BadResource(&'static str),
}

impl std::fmt::Display for ConfigError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ConfigError::Io(e) => write!(f, "io error: {}", e),
            ConfigError::Json(e) => write!(f, "json parse error: {}", e),
            ConfigError::MissingKey(k) => write!(
                f,
                "game-configs.json missing {}; check the rules snapshot",
                k
            ),
            ConfigError::MissingShorthand(sh) => {
                write!(f, "no unit with shorthand {} in unitInformation", sh)
            }
            ConfigError::BadResource(k) => {
                write!(f, "resources missing or non-numeric {}", k)
            }
        }
    }
}

impl std::error::Error for ConfigError {}

impl From<std::io::Error> for ConfigError {
    fn from(e: std::io::Error) -> Self {
        ConfigError::Io(e)
    }
}

impl From<serde_json::Error> for ConfigError {
    fn from(e: serde_json::Error) -> Self {
        ConfigError::Json(e)
    }
}

impl SimConfig {
    /// Read the same rules file the match runner passes to Java.
    pub fn load(path: &Path) -> Result<Self, ConfigError> {
        let file = File::open(path)?;
        let reader = BufReader::new(file);
        let raw: Value = serde_json::from_reader(reader)?;
        Self::from_json(&raw)
    }

    /// Read only the fields that affect a simulation.
    pub fn from_json(raw: &Value) -> Result<Self, ConfigError> {
        let units = raw
            .get("unitInformation")
            .and_then(Value::as_array)
            .ok_or(ConfigError::MissingKey("unitInformation"))?;

        let unit = |code: &'static str| {
            units
                .iter()
                .rfind(|u| u["shorthand"] == code)
                .ok_or(ConfigError::MissingShorthand(code))
        };
        let wall = unit(SH_WALL)?;
        let support = unit(SH_SUPPORT)?;
        let turret = unit(SH_TURRET)?;

        let r = raw
            .get("resources")
            .and_then(Value::as_object)
            .ok_or(ConfigError::MissingKey("resources"))?;

        let rf = |k: &'static str| -> Result<f32, ConfigError> {
            r.get(k)
                .and_then(Value::as_f64)
                .map(|d| d as f32)
                .ok_or(ConfigError::BadResource(k))
        };
        let ri = |k: &'static str| -> Result<i32, ConfigError> {
            r.get(k)
                .and_then(Value::as_f64)
                .map(|d| d as i32)
                .ok_or(ConfigError::BadResource(k))
        };
        let cores_for_player_damage = r
            .get("coresForPlayerDamage")
            .and_then(Value::as_f64)
            .map(|d| d as f32)
            .unwrap_or(1.0);

        let resources = Resources {
            starting_hp: rf("startingHP")?,
            starting_sp: rf("startingCores")?,
            starting_mp: rf("startingBits")?,
            mp_decay_per_round: rf("bitDecayPerRound")?,
            mp_income_per_round: rf("bitsPerRound")?,
            sp_income_per_round: rf("coresPerRound")?,
            mp_cap: rf("maxBits")?,
            bit_ramp_interval: ri("turnIntervalForBitSchedule")?,
            bit_ramp_cap_growth: rf("bitRampBitCapGrowthRate")?,
            round_start_bit_ramp: ri("roundStartBitRamp")?,
            bit_growth_rate: rf("bitGrowthRate")?,
            cores_for_player_damage,
        };

        Ok(Self {
            wall_base: structure_spec(wall, false),
            wall_upg: structure_spec(wall, true),
            support_base: structure_spec(support, false),
            support_upg: structure_spec(support, true),
            turret_base: structure_spec(turret, false),
            turret_upg: structure_spec(turret, true),
            scout: mobile_spec(unit(SH_SCOUT)?),
            demolisher: mobile_spec(unit(SH_DEMOLISHER)?),
            interceptor: mobile_spec(unit(SH_INTERCEPTOR)?),
            resources,
        })
    }

    /// Panics if `type_idx` is not a structure.
    pub fn structure_spec(&self, type_idx: i32, upgraded: bool) -> &StructureSpec {
        match (type_idx, upgraded) {
            (IDX_WALL, false) => &self.wall_base,
            (IDX_WALL, true) => &self.wall_upg,
            (IDX_SUPPORT, false) => &self.support_base,
            (IDX_SUPPORT, true) => &self.support_upg,
            (IDX_TURRET, false) => &self.turret_base,
            (IDX_TURRET, true) => &self.turret_upg,
            _ => panic!("not a structure type: {}", type_idx),
        }
    }

    /// Panics if `type_idx` is not a mobile unit.
    pub fn mobile_spec(&self, type_idx: i32) -> &MobileSpec {
        match type_idx {
            IDX_SCOUT => &self.scout,
            IDX_DEMOLISHER => &self.demolisher,
            IDX_INTERCEPTOR => &self.interceptor,
            _ => panic!("not a mobile type: {}", type_idx),
        }
    }
}
