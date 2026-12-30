#include <catch2/catch_message.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/generators/catch_generators.hpp>

#include "libslic3r/Config.hpp"
#include "libslic3r/MachineTopology.hpp"
#include "libslic3r/PrintConfig.hpp"
#include "libslic3r/libslic3r.h"

#include <cstddef>
#include <map>
#include <string>
#include <utility>
#include <vector>

using namespace Slic3r;

namespace {

std::vector<std::pair<int, int>> toolheads_and_positions(const std::vector<LaneFeed> &lanes)
{
    std::vector<std::pair<int, int>> pairs;
    for (const LaneFeed &lane : lanes)
        pairs.emplace_back(lane.toolhead, lane.position);
    return pairs;
}

// A full config for a printer with `toolheads` nozzles and the given map text.
DynamicPrintConfig printer_config(size_t toolheads, const std::string &lane_feeds, bool single_extruder_multi_material = false)
{
    DynamicPrintConfig config = DynamicPrintConfig::full_print_config();
    config.set_key_value("nozzle_diameter", new ConfigOptionFloats(toolheads, 0.4));
    config.set_key_value("single_extruder_multi_material", new ConfigOptionBool(single_extruder_multi_material));
    config.set_key_value("lane_feeds", new ConfigOptionString(lane_feeds));
    return config;
}

int filament_map_mode(const DynamicPrintConfig &config)
{
    return config.option("filament_map_mode")->getInt();
}

} // namespace

TEST_CASE("parse_lane_feeds reads one 1-based toolhead per lane", "[LaneFeeds]")
{
    CHECK(parse_lane_feeds("1,1,2,3,4", 4) == std::vector<int>({ 1, 1, 2, 3, 4 }));
    CHECK(parse_lane_feeds(" 1 , 1,2 ,3, 4 ", 4) == std::vector<int>({ 1, 1, 2, 3, 4 }));
    CHECK(parse_lane_feeds("2", 2) == std::vector<int>({ 2 }));
}

TEST_CASE("parse_lane_feeds rejects text that is not a list of the printer's toolheads", "[LaneFeeds]")
{
    const std::string text = GENERATE(as<std::string>(),
        "",          // blank
        "   ",       // blank
        "1,x,2",     // not a number
        "1,1.5",     // not an integer
        "1,,2",      // empty entry
        "1,2,5",     // past the toolhead count
        "0,1",       // toolheads are numbered from 1
        "-1,1");
    CAPTURE(text);
    CHECK(parse_lane_feeds(text, 4).empty());
}

TEST_CASE("A lane behind a filament switch lists both of its toolheads", "[LaneFeeds]")
{
    using Choices = std::vector<std::vector<int>>;
    CHECK(parse_lane_feed_choices("1,2|3, 3 | 2 ,4", 4) == Choices{ { 1 }, { 2, 3 }, { 3, 2 }, { 4 } });
    // The first toolhead of each lane is where it rests.
    CHECK(parse_lane_feeds("1,2|3,3|2,4", 4) == std::vector<int>({ 1, 2, 3, 4 }));
    CHECK(parse_lane_feed_choices("1,1,2,3,4", 4) == Choices{ { 1 }, { 1 }, { 2 }, { 3 }, { 4 } });
}

TEST_CASE("A filament switch lane entry is rejected when it is not two different toolheads", "[LaneFeeds]")
{
    const std::string text = GENERATE(as<std::string>(),
        "1,2|2",     // the same toolhead twice
        "1,2|3|4",   // more than a switch's two outlets
        "1,2|",      // empty choice
        "1,|3",      // empty choice
        "1,2|5");    // past the toolhead count
    CAPTURE(text);
    CHECK(parse_lane_feed_choices(text, 4).empty());
    CHECK(parse_lane_feeds(text, 4).empty());
}

TEST_CASE("lane_feeds_from_extruder_choices writes both toolheads of a filament switch lane", "[LaneFeeds]")
{
    CHECK(lane_feeds_from_extruder_choices({ { 0 }, { 1, 2 }, { 2, 1 }, { 3 } }, 4) == "1,2|3,3|2,4");
    CHECK(lane_feeds_from_extruder_choices({ { 0 }, {} }, 4).empty());
    CHECK(lane_feeds_from_extruder_choices({ { 0 }, { 1, 1 } }, 4).empty());
    CHECK(lane_feeds_from_extruder_choices({ { 0 }, { 1, 4 } }, 4).empty());
    CHECK(lane_feeds_from_extruder_choices({ { 0 }, { 0, 1, 2 } }, 4).empty());
}

TEST_CASE("A filament switch lane keeps both toolheads beside lanes that name a position", "[LaneFeeds]")
{
    using Choices = std::vector<std::vector<int>>;
    CHECK(parse_lane_feed_choices("1:3,2|3", std::vector<int>{ 9, 1, 1 }) == Choices{ { 1 }, { 2, 3 } });
    CHECK(parse_lane_feed_choices("1:3|2", std::vector<int>{ 9, 1, 1 }).empty());
    CHECK(parse_lane_feed_choices("2|1:3", std::vector<int>{ 9, 1, 1 }).empty());
}

TEST_CASE("parse_lane_feeds rejects a list that names a position", "[LaneFeeds]")
{
    const std::string text = GENERATE(as<std::string>(), "1:1", "1,2:1", "1:1,2");
    CAPTURE(text);
    CHECK(parse_lane_feeds(text, 2).empty());
}

TEST_CASE("parse_lane_feed_list reads a toolhead and a position on it for each lane", "[LaneFeeds]")
{
    using Lanes = std::vector<std::pair<int, int>>;
    const auto [text, expected] = GENERATE(table<std::string, Lanes>({
        {"1:1,1:9", Lanes{{1, 1}, {1, 9}}},
        {"1:3", Lanes{{1, 3}}},
        {"1,2:6", Lanes{{1, 0}, {2, 6}}},
        {" 1 : 2 , 2:1 ", Lanes{{1, 2}, {2, 1}}},
        {"2,1", Lanes{{2, 0}, {1, 0}}},
    }));
    CAPTURE(text);
    CHECK(toolheads_and_positions(parse_lane_feed_list(text, {9, 6})) == expected);
}

TEST_CASE("parse_lane_feed_list rejects what is not a toolhead or a position on it", "[LaneFeeds]")
{
    const std::string text = GENERATE(as<std::string>(),
        "", "1:", ":1", "1:0", "1:10", "2:1", "2:2", "3:1", "0:1", "1:x", "1:-1", "1:1.5", "1:1:1", "1::1", "1:1234567890", "1:1,",
        "1:1,,1:2", "1,1:10", "1:1,x");
    CAPTURE(text);
    CHECK(parse_lane_feed_list(text, {9, 1}).empty());
}

TEST_CASE("lane_feed_list_text writes back the list that parse_lane_feed_list read", "[LaneFeeds]")
{
    const auto [text, positions] = GENERATE(table<std::string, std::vector<int>>({
        {"2,1,1,3,2", {1, 1, 1}},
        {"1:1,1:1,1:2", {9}},
        {"1,2:1,2:2,2:3", {1, 6}},
        {"1,1,1,1", {9}},
        {"", {1, 1}},
    }));
    CAPTURE(text);
    CHECK(lane_feed_list_text(parse_lane_feed_list(text, positions)) == text);
}

TEST_CASE("A list of more than MAXIMUM_EXTRUDER_NUMBER entries is void", "[LaneFeeds]")
{
    const auto entries = [](size_t count) {
        std::string text = "1";
        for (size_t i = 1; i < count; ++i)
            text += ",1";
        return text;
    };
    CHECK(parse_lane_feeds(entries(MAXIMUM_EXTRUDER_NUMBER), 1).size() == MAXIMUM_EXTRUDER_NUMBER);
    CHECK(parse_lane_feeds(entries(MAXIMUM_EXTRUDER_NUMBER + 1), 1).empty());
    CHECK(parse_lane_feed_list(entries(MAXIMUM_EXTRUDER_NUMBER), {1}).size() == MAXIMUM_EXTRUDER_NUMBER);
    CHECK(parse_lane_feed_list(entries(MAXIMUM_EXTRUDER_NUMBER + 1), {1}).empty());
}

TEST_CASE("parse_lane_feed_list takes its toolhead count from the positions", "[LaneFeeds]")
{
    CHECK(parse_lane_feed_list("1,2", {1}).empty());
    CHECK(parse_lane_feed_list("1,2", {1, 1}).size() == 2);
}

TEST_CASE("apply_lane_feeds writes the filament map and selects the manual mode", "[LaneFeeds]")
{
    SECTION("slots past the end of the list keep their toolhead") {
        DynamicPrintConfig config = printer_config(4, "1,1,2,3,4");
        config.set_key_value("filament_diameter", new ConfigOptionFloats(6, 1.75));
        config.set_key_value("filament_map", new ConfigOptionInts{ 4, 4, 4, 4, 1, 3 });
        config.set_key_value("filament_map_mode", new ConfigOptionEnum<FilamentMapMode>(fmmAutoForFlush));

        REQUIRE(apply_lane_feeds(config));
        CHECK(config.option<ConfigOptionInts>("filament_map")->values == std::vector<int>({ 1, 1, 2, 3, 4, 3 }));
        CHECK(filament_map_mode(config) == int(fmmManual));
    }

    SECTION("a printer the map does not apply to is left alone") {
        const bool single_extruder_multi_material = GENERATE(false, true);
        // Blank text on a multi-toolhead printer, or valid text on a single-nozzle setup.
        DynamicPrintConfig config = single_extruder_multi_material ? printer_config(4, "1,1,2,3,4", true) : printer_config(4, "");
        config.set_key_value("filament_map", new ConfigOptionInts{ 4, 3, 2, 1, 1 });
        config.set_key_value("filament_map_mode", new ConfigOptionEnum<FilamentMapMode>(fmmAutoForFlush));

        REQUIRE_FALSE(apply_lane_feeds(config));
        CHECK(config.option<ConfigOptionInts>("filament_map")->values == std::vector<int>({ 4, 3, 2, 1, 1 }));
        CHECK(filament_map_mode(config) == int(fmmAutoForFlush));
    }

    SECTION("a filament map apart from the config, as the GUI's full config builds, gets the same wiring") {
        DynamicPrintConfig config = printer_config(4, "1,1,2,3,4");
        std::vector<int> filament_map{ 4, 4, 4, 4, 1, 3 };

        REQUIRE(apply_lane_feeds(config, filament_map));
        CHECK(filament_map == std::vector<int>({ 1, 1, 2, 3, 4, 3 }));
        // Fewer filaments than lanes take the first lanes.
        std::vector<int> short_map{ 4, 4 };
        REQUIRE(apply_lane_feeds(config, short_map));
        CHECK(short_map == std::vector<int>({ 1, 1 }));

        std::vector<int> unwired_map{ 4, 3 };
        config = printer_config(4, "");
        REQUIRE_FALSE(apply_lane_feeds(config, unwired_map));
        CHECK(unwired_map == std::vector<int>({ 4, 3 }));
    }
}

TEST_CASE("filaments_sharing_a_toolhead lists the filaments of each toolhead that has several", "[LaneFeeds]")
{
    using FilamentsOfToolhead = std::map<int, std::vector<size_t>>;

    SECTION("one shared toolhead") {
        CHECK(filaments_sharing_a_toolhead({ 1, 1, 2, 3, 4 }, { 0, 1, 2, 3, 4 }) == FilamentsOfToolhead{ { 1, { 0, 1 } } });
    }

    SECTION("several shared toolheads keep the order of the filaments") {
        CHECK(filaments_sharing_a_toolhead({ 2, 1, 2, 1, 3 }, { 0, 1, 2, 3, 4 }) == FilamentsOfToolhead{ { 1, { 1, 3 } }, { 2, { 0, 2 } } });
    }

    SECTION("only the given filaments count") {
        CHECK(filaments_sharing_a_toolhead({ 1, 1, 2, 2 }, { 0, 2, 3 }) == FilamentsOfToolhead{ { 2, { 2, 3 } } });
    }

    SECTION("nothing without a shared toolhead, a list, or a toolhead for the filament") {
        CHECK(filaments_sharing_a_toolhead({ 1, 2, 3, 4 }, { 0, 1, 2, 3 }).empty());
        CHECK(filaments_sharing_a_toolhead({}, { 0, 1 }).empty());
        CHECK(filaments_sharing_a_toolhead({ 1 }, { 0, 1, 2 }).empty());
    }
}

TEST_CASE("switcher_lanes reads each lane's own toolhead, its other one and its switch inlet from the list", "[LaneFeeds]")
{
    DynamicPrintConfig config = DynamicPrintConfig::full_print_config();
    config.set_deserialize_strict({ { "nozzle_diameter", "0.4,0.4,0.4,0.4" }, { "single_extruder_multi_material", "0" } });

    SECTION("lanes of one switch rest on either outlet, each inlet across from its own") {
        config.set_deserialize_strict({ { "lane_feeds", "1,2|3,3|2,2|3,4" } });
        const SwitcherLanes lanes = switcher_lanes(config);
        CHECK(lanes.own == std::vector<int>{ 0, 1, 2, 1, 3 });
        CHECK(lanes.other == std::vector<int>{ -1, 2, 1, 2, -1 });
        CHECK(lanes.inlet == std::vector<int>{ -1, 0, 1, 0, -1 });
    }
    SECTION("a second switch takes the next two inlets") {
        config.set_deserialize_strict({ { "lane_feeds", "1|2,3|4,4|3" } });
        CHECK(switcher_lanes(config).inlet == std::vector<int>{ 0, 2, 3 });
    }
    SECTION("nothing without an active list") {
        config.set_deserialize_strict({ { "lane_feeds", "" } });
        CHECK(switcher_lanes(config).empty());
        config.set_deserialize_strict({ { "lane_feeds", "1,2|3" }, { "single_extruder_multi_material", "1" } });
        CHECK(switcher_lanes(config).empty());
    }
}

TEST_CASE("pin_lane_toolheads puts the lanes named on that toolhead alone", "[LaneFeeds]")
{
    // 0-based toolheads, -1 keeps the lane's entry.
    CHECK(pin_lane_toolheads("1,2|3,3|2", { -1, 2, -1 }, 3) == "1,3,3|2");
    CHECK(pin_lane_toolheads("1,2|3", { 1, 1 }, 3) == "2,2");
    // Lanes past the list keep nothing to pin, and a list that does not parse stays as it is.
    CHECK(pin_lane_toolheads("1,2", { -1, -1, 0 }, 3) == "1,2");
    CHECK(pin_lane_toolheads("1,x", { 0 }, 3) == "1,x");
}

TEST_CASE("filaments_reaching_a_toolhead counts a filament switch lane on both of its toolheads", "[LaneFeeds]")
{
    using FilamentsOfToolhead = std::map<int, std::vector<size_t>>;
    CHECK(filaments_reaching_a_toolhead({ { 1 }, { 2, 3 }, { 3, 2 }, { 4 } }, { 0, 1, 2, 3 }) ==
          FilamentsOfToolhead{ { 2, { 1, 2 } }, { 3, { 1, 2 } } });
    CHECK(filaments_reaching_a_toolhead({ { 1 }, { 1, 2 }, { 2 } }, { 0, 1, 2 }) == FilamentsOfToolhead{ { 1, { 0, 1 } }, { 2, { 1, 2 } } });
}
