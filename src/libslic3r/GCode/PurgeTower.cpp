#include "PurgeTower.hpp"

#include "../Config.hpp"
#include "../Geometry.hpp"
#include "../MultiNozzleUtils.hpp"
#include "../Point.hpp"
#include "../Print.hpp"
#include "../PrintConfig.hpp"
#include "../libslic3r.h"
#include "ToolOrdering.hpp"
#include "WipeTower.hpp"
#include "WipeTower2.hpp"

#include <Eigen/Geometry>

#include <algorithm>
#include <cassert>
#include <cstddef>
#include <map>
#include <set>
#include <utility>
#include <vector>

namespace Slic3r {

namespace {

class Type1PurgeTower : public PurgeTower
{
public:
    void build(const Print &print, WipeTowerData &data, FakeWipeTower &fake) const override;
    bool primes_every_extruder() const override { return false; }
    bool primes_at_print_start(const PrintConfig & /*config*/) const override { return false; }
    bool has_final_purge() const override { return false; }
    bool offsets_ribs_before_rotating() const override { return false; }
    bool supports_cone_wall() const override { return false; }
};

class Type2PurgeTower : public PurgeTower
{
public:
    void build(const Print &print, WipeTowerData &data, FakeWipeTower &fake) const override;
    bool primes_every_extruder() const override { return true; }
    bool primes_at_print_start(const PrintConfig &config) const override { return config.single_extruder_multi_material_priming; }
    bool has_final_purge() const override { return true; }
    bool offsets_ribs_before_rotating() const override { return true; }
    bool supports_cone_wall() const override { return true; }

private:
    // Whether each tool change purges the flush volume of the filament pair rather than the prime volume.
    static bool purges_flush_volumes(const PrintConfig &config)
    {
        return config.purge_in_prime_tower && config.single_extruder_multi_material;
    }
};

void Type1PurgeTower::build(const Print &print, WipeTowerData &data, FakeWipeTower &fake) const
{
    const PrintConfig &config = print.config();
    const unsigned int number_of_extruders = (unsigned int) (config.filament_colour.values.size());

    // in BBL machine, wipe tower is only use to prime extruder. So just use a global wipe volume.
    WipeTower wipe_tower(config, print.get_plate_index(), print.get_plate_origin(), data.tool_ordering.first_extruder(),
                         data.tool_ordering.empty() ? 0.f : data.tool_ordering.back().print_z, data.tool_ordering.all_extruders(),
                         print.is_BBL_printer());
    // Orca: the tower's first-layer flow follows the user's first-layer flow ratio (BBS reads
    // its initial_layer_flow_ratio here — STUDIO-14254; first_layer_flow_ratio is Orca's analog,
    // default 1.0 in both). Honor the set_other_flow_ratios gate that governs the option
    // everywhere else.
    wipe_tower.set_first_layer_flow_ratio(print.default_object_config().set_other_flow_ratios
                                              ? float(print.default_region_config().first_layer_flow_ratio)
                                              : 1.f);
    wipe_tower.set_has_tpu_filament(print.has_tpu_filament());
    // The tower's first layer needs a foundation only when something else prints on the first layer.
    wipe_tower.set_foundation_required(!data.tool_ordering.empty() &&
                                       (data.tool_ordering.front().has_object ||
                                        data.tool_ordering.front().has_support));
    // Per-layer filament->nozzle grouping. sort_and_build_data() above publishes it on the Print
    // for by-layer prints; by-object prints publish only later (psSkirtBrim), so fall back to the
    // ToolOrdering's own copy there. set_extruder() below dereferences it, so it must be set first.
    auto print_group_result = print.get_layered_nozzle_group_result();
    const MultiNozzleUtils::LayeredNozzleGroupResult &nozzle_group_result =
        print_group_result ? *print_group_result : data.tool_ordering.get_layered_nozzle_group_result();
    wipe_tower.set_nozzle_group_result(nozzle_group_result);
    {
        // Orca: acceleration options are object-scope (PrintConfig members in BBS), so resolve
        // the per-variant columns here; initial_layer_travel_acceleration is FloatOrPercent
        // over travel_acceleration and needs the full config to resolve.
        std::vector<double> first_layer_travel_accels;
        for (size_t i = 0; i < config.initial_layer_travel_acceleration.values.size(); ++i)
            first_layer_travel_accels.emplace_back(print.full_print_config().get_abs_value_at("initial_layer_travel_acceleration", i));
        wipe_tower.set_accelerations(print.default_object_config().default_acceleration.values,
                                     print.default_object_config().initial_layer_acceleration.values,
                                     print.default_object_config().travel_acceleration.values,
                                     first_layer_travel_accels);
    }
    // Feed the has_filament_switcher device flag (develop-only dynamic key, read defensively from
    // the full config — no shipping profile sets it) and the shared printable bed used by the PETG
    // pre-extrusion offset clamp. Both are inert unless has_filament_switcher is set.
    {
        const ConfigOptionBool* hfs = print.full_print_config().option<ConfigOptionBool>("has_filament_switcher");
        wipe_tower.set_has_filament_switcher(hfs && hfs->value);
    }
    wipe_tower.set_shared_print_bed(print.get_extruder_shared_printable_polygon());
    // Set the extruder & material properties at the wipe tower object.
    for (size_t i = 0; i < number_of_extruders; ++i)
        wipe_tower.set_extruder(i, config, i);

    // BBS: remove priming logic
    // data.priming = Slic3r::make_unique<std::vector<WipeTower::ToolChangeResult>>(
    //    wipe_tower.prime((float)print.skirt_first_layer_height(), data.tool_ordering.all_extruders(), false));

    std::set<int> used_filament_ids;

    // Lets go through the wipe tower layers and determine pairs of extruder changes for each
    // to pass to wipe_tower (so that it can use it for planning the layout of the tower)
    {
    // Get wiping matrix to get number of extruders and convert vector<double> to vector<float>:
    bool               is_mutli_extruder = config.nozzle_diameter.values.size() > 1;
    size_t nozzle_nums = config.nozzle_diameter.values.size();
    using FlushMatrix = std::vector<std::vector<float>>;
    std::vector<FlushMatrix> multi_extruder_flush;
    for (size_t nozzle_id = 0; nozzle_id < nozzle_nums; ++nozzle_id) {
        std::vector<float> flush_matrix(cast<float>(get_flush_volumes_matrix(config.flush_volumes_matrix.values, nozzle_id, nozzle_nums)));
        std::vector<std::vector<float>> wipe_volumes;
        for (unsigned int i = 0; i < number_of_extruders; ++i)
            wipe_volumes.push_back(std::vector<float>(flush_matrix.begin() + i * number_of_extruders, flush_matrix.begin() + (i + 1) * number_of_extruders));

        multi_extruder_flush.emplace_back(wipe_volumes);
    }

    // Per-carousel-slot purge tracking via NozzleStatusRecorder (BBS pattern); the layered
    // group result set on the tower above resolves each filament to its nozzle slot per layer.
    MultiNozzleUtils::NozzleStatusRecorder nozzle_recorder;

    std::vector<int>filament_maps = print.get_filament_maps();
    int layer_idx = -1;

    unsigned int current_filament_id = data.tool_ordering.first_extruder();
    // Initialize NozzleStatusRecorder with the first filament's carousel slot
    {
        auto nozzle = nozzle_group_result.get_nozzle_for_filament(current_filament_id, layer_idx);
        if (nozzle)
            nozzle_recorder.set_nozzle_status(nozzle->group_id, current_filament_id, nozzle->extruder_id);
    }

    for (auto& layer_tools : data.tool_ordering.layer_tools()) { // for all layers
        ++layer_idx;

        if (!layer_tools.has_wipe_tower) continue;
        bool first_layer = &layer_tools == &data.tool_ordering.front();
        wipe_tower.plan_toolchange((float)layer_tools.wipe_tower_print_z, (float)layer_tools.wipe_tower_layer_height, current_filament_id, current_filament_id);

        used_filament_ids.insert(layer_tools.extruders.begin(), layer_tools.extruders.end());

        for (const auto filament_id : layer_tools.extruders) {
            if (filament_id == current_filament_id)
                continue;

            float volume_to_purge = 0;

            // Per-carousel-slot purge tracking via NozzleStatusRecorder
            {
                auto nozzle_info = nozzle_group_result.get_nozzle_for_filament(filament_id, layer_idx);
                if (nozzle_info) {
                    int extruder_id = nozzle_info->extruder_id;
                    int nozzle_id   = nozzle_info->group_id;
                    int prev_nozzle_filament = nozzle_recorder.get_filament_in_nozzle(nozzle_id);

                    if (!nozzle_recorder.is_nozzle_empty(nozzle_id) &&
                        static_cast<int>(filament_id) != prev_nozzle_filament) {
                        volume_to_purge = multi_extruder_flush[extruder_id][prev_nozzle_filament][filament_id];
                        // Fast purge mode uses flush_multiplier_fast; Default is inert.
                        float flush_multiplier = (config.prime_volume_mode == PrimeVolumeMode::pvmFast)
                            ? config.flush_multiplier_fast.get_at(extruder_id)
                            : config.flush_multiplier.get_at(extruder_id);
                        volume_to_purge *= flush_multiplier;
                        volume_to_purge = layer_tools.wiping_extrusions().mark_wiping_extrusions(
                            print, current_filament_id, filament_id, volume_to_purge);
                    }
                    nozzle_recorder.set_nozzle_status(nozzle_id, filament_id, extruder_id);
                }
            }

            //During the filament change, the extruder will extrude an extra length of grab_length for the corresponding detection, so the purge can reduce this length.
            int grab_extruder_id = filament_maps[filament_id] - 1;
            float grab_purge_volume = config.grab_length.get_at(grab_extruder_id) * 2.4; //(diameter/2)^2*PI=2.4
            volume_to_purge = std::max(0.f, volume_to_purge - grab_purge_volume);

            // Prime volume per-filament: the tower now picks extruder-change vs nozzle-change
            // (carousel) internally per plan layer, so pass both candidates (BBS pattern).
            float wipe_volume_ec = filament_id < config.filament_prime_volume.values.size()
                ? config.filament_prime_volume.values[filament_id]
                : (float) config.prime_volume;
            float wipe_volume_nc = filament_id < config.filament_prime_volume_nc.values.size()
                ? config.filament_prime_volume_nc.values[filament_id]
                : (float) config.prime_volume;
            if (config.prime_volume_mode == PrimeVolumeMode::pvmSaving) {
                wipe_volume_ec = 15.f;
                wipe_volume_nc = 15.f;
            }

            wipe_tower.plan_toolchange((float)layer_tools.wipe_tower_print_z, (float)layer_tools.wipe_tower_layer_height, current_filament_id, filament_id,
                wipe_volume_ec, wipe_volume_nc, volume_to_purge);
            current_filament_id = filament_id;
        }
        layer_tools.wiping_extrusions().ensure_perimeters_infills_order(print);

        // if enable timelapse, slice all layer
        if (config.enable_wrapping_detection || print.enable_timelapse_print()) {
            if (layer_tools.wipe_tower_partitions == 0) wipe_tower.set_last_layer_extruder_fill(false);
            continue;
        }

        if (&layer_tools == &data.tool_ordering.back() || (&layer_tools + 1)->wipe_tower_partitions == 0)
            break;
    }
    }

    wipe_tower.set_used_filament_ids(std::vector<int>(used_filament_ids.begin(), used_filament_ids.end()));

    std::vector<int> categories;
    for (size_t i = 0; i < config.filament_adhesiveness_category.values.size(); ++i) {
        categories.push_back(config.filament_adhesiveness_category.get_at(i));
    }
    wipe_tower.set_filament_categories(categories);

    // Generate the wipe tower layers.
    data.tool_changes.reserve(data.tool_ordering.layer_tools().size());
    wipe_tower.generate_new(data.tool_changes);
    data.depth      = wipe_tower.get_depth();
    data.width      = wipe_tower.width();
    data.brim_width = wipe_tower.get_brim_width();
    data.bbx = wipe_tower.get_bbx();
    data.rib_offset = wipe_tower.get_rib_offset();

    // Unload the current filament over the purge tower.
    coordf_t layer_height = print.objects().front()->config().layer_height.value;
    bool generate_final_purge = true;
    if (data.tool_ordering.back().wipe_tower_partitions > 0) {
        // The wipe tower goes up to the last layer of the print.
        if (wipe_tower.layer_finished()) {
            // The wipe tower is printed to the top of the print and it has no space left for the final extruder purge.
            // Lift Z to the next layer.
            wipe_tower.set_layer(float(data.tool_ordering.back().print_z + layer_height), float(layer_height), 0, false,
                                 true);
        } else {
            // There is yet enough space at this layer of the wipe tower for the final purge.
        }
    } else {
        // The wipe tower does not reach the last print layer.
        // Skip final purge to avoid generating purge lines in mid-air.
        assert(data.tool_ordering.back().wipe_tower_partitions == 0);
        generate_final_purge = false;
    }
    data.final_purge = generate_final_purge
        ? Slic3r::make_unique<WipeTower::ToolChangeResult>(wipe_tower.tool_change((unsigned int)(-1)))
        : Slic3r::make_unique<WipeTower::ToolChangeResult>();

    data.used_filament         = wipe_tower.get_used_filament();
    data.number_of_toolchanges = wipe_tower.get_number_of_toolchanges();
    data.construct_mesh(wipe_tower.width(), wipe_tower.get_depth(), wipe_tower.get_height(), wipe_tower.get_brim_width(), config.wipe_tower_wall_type.value == WipeTowerWallType::wtwRib,
                                     wipe_tower.get_rib_width(), wipe_tower.get_rib_length(), config.wipe_tower_fillet_wall.value);
    const Vec3d origin                      = print.get_plate_origin();
    fake.rib_offset = wipe_tower.get_rib_offset();
    fake.set_fake_extrusion_data(wipe_tower.position() + fake.rib_offset, wipe_tower.width(), wipe_tower.get_height(), wipe_tower.get_layer_height(),
                                              data.depth,
                                              data.brim_width, {scale_(origin.x()), scale_(origin.y())});
    fake.outer_wall = wipe_tower.get_outer_wall();
}

// Orca: which filament each toolhead holds on a multi-toolhead printer fed by a filament switcher,
// from the toolhead each filament slot's lane rests on (switcher_lanes(), -1 = not known).
class ToolheadLoads
{
public:
    explicit ToolheadLoads(std::vector<int> toolheads) : m_toolheads(std::move(toolheads)) {}

    // Records a change to `filament` and returns the filament its toolhead held before when that is a lane
    // change, else -1: a switch to a toolhead that already holds it, the toolhead's first use in the print
    // (what it holds then is not known), or a filament with no known toolhead. A lane that filament_switch_by_layer
    // moves loads into its toolhead on the layer (layer_toolheads, LayerTools::switch_toolheads); the toolhead it
    // leaves keeps it as what it held, which its nozzle still has to flush.
    int change_to(unsigned int filament, const std::vector<int> &layer_toolheads = {})
    {
        if (filament >= m_toolheads.size() || m_toolheads[filament] < 0)
            return -1;
        const int toolhead = filament < layer_toolheads.size() && layer_toolheads[filament] >= 0 ? layer_toolheads[filament] : m_toolheads[filament];
        const auto [held, first_use] = m_held.try_emplace(toolhead, int(filament));
        const int before             = first_use ? -1 : held->second;
        held->second                 = int(filament);
        return before != int(filament) ? before : -1;
    }

private:
    std::vector<int>   m_toolheads;
    std::map<int, int> m_held; // toolhead -> the filament it holds
};

void Type2PurgeTower::build(const Print &print, WipeTowerData &data, FakeWipeTower &fake) const
{
    const PrintConfig &config = print.config();
    const unsigned int number_of_extruders = (unsigned int) (config.filament_colour.values.size());

    // Get wiping matrix to get number of extruders and convert vector<double> to vector<float>:
    std::vector<float> flush_matrix(cast<float>(config.flush_volumes_matrix.values));
    // Extract purging volumes for each extruder pair:
    std::vector<std::vector<float>> wipe_volumes;
    for (unsigned int i = 0; i<number_of_extruders; ++i)
        wipe_volumes.push_back(std::vector<float>(flush_matrix.begin()+i*number_of_extruders, flush_matrix.begin()+(i+1)*number_of_extruders));

    // Orca: itertate over wipe_volumes and change the non-zero values to the prime_volume
    if (!purges_flush_volumes(config)) {
        for (unsigned int i = 0; i < number_of_extruders; ++i) {
            for (unsigned int j = 0; j < number_of_extruders; ++j) {
                if (wipe_volumes[i][j] > 0) {
                    wipe_volumes[i][j] = config.prime_volume;
                }
            }
        }
    }
    // Initialize the wipe tower.
    WipeTower2 wipe_tower(config, print.default_region_config(), print.get_plate_index(), print.get_plate_origin(), wipe_volumes,
                          data.tool_ordering.first_extruder(), print.is_BBL_printer());

    // wipe_tower.set_retract();
    // wipe_tower.set_zhop();

    // Set the extruder & material properties at the wipe tower object.
    for (size_t i = 0; i < number_of_extruders; ++i)
        wipe_tower.set_extruder(i, config);

    data.priming = Slic3r::make_unique<std::vector<WipeTower::ToolChangeResult>>(
        wipe_tower.prime((float)print.skirt_first_layer_height(), data.tool_ordering.all_extruders(), false));

    // Lets go through the wipe tower layers and determine pairs of extruder changes for each
    // to pass to wipe_tower (so that it can use it for planning the layout of the tower)
    {
        unsigned int current_extruder_id = data.tool_ordering.all_extruders().back();
        // Orca: with Purge in prime tower on a multi-toolhead printer fed by a filament switcher, a lane change
        // on a toolhead flushes on the tower from the filament that toolhead held, and a switch to a toolhead
        // that already holds its filament only primes. The changes are followed in the order GCode makes them:
        // priming loads every extruder, else the print starts on the last one.
        const std::vector<int> lane_toolheads = print.lane_toolheads();
        ToolheadLoads toolhead_loads(print.flushes_lane_changes_on_tower() ? lane_toolheads : std::vector<int>());
        // With filament_switch_by_layer each layer has its own toolheads (LayerTools::switch_toolheads, empty when
        // no lane moves): a lane loads into the toolhead of the layer that changes to it, and the current filament
        // changes tools to itself on a layer that prints it on another toolhead than the one it is in.
        const std::vector<int> &first_toolheads = data.tool_ordering.front().switch_toolheads;
        if (config.single_extruder_multi_material_priming)
            for (unsigned int extruder_id : data.tool_ordering.all_extruders())
                toolhead_loads.change_to(extruder_id, first_toolheads);
        else
            toolhead_loads.change_to(current_extruder_id, first_toolheads);
        int current_toolhead = current_extruder_id < first_toolheads.size() ? first_toolheads[current_extruder_id] : -1;
        for (auto &layer_tools : data.tool_ordering.layer_tools()) { // for all layers
            if (!layer_tools.has_wipe_tower)
                continue;
            bool first_layer = &layer_tools == &data.tool_ordering.front();
            wipe_tower.plan_toolchange((float) layer_tools.wipe_tower_print_z, (float) layer_tools.wipe_tower_layer_height, current_extruder_id,
                                       current_extruder_id, false);
            const std::vector<int> &layer_toolheads = layer_tools.switch_toolheads;
            for (const auto extruder_id : layer_tools.extruders) {
                const bool moves = extruder_id == current_extruder_id && extruder_id < layer_toolheads.size() &&
                                   layer_toolheads[extruder_id] != current_toolhead;
                if ((first_layer && extruder_id == data.tool_ordering.all_extruders().back()) || extruder_id !=
                    current_extruder_id || moves) {
                    float     volume_to_wipe = config.prime_volume;
                    const int lane_from      = toolhead_loads.change_to(extruder_id, layer_toolheads);
                    if (purges_flush_volumes(config) || lane_from >= 0) {
                        // The filament flushed out: the lane this toolhead held, or the previous tool on a single nozzle.
                        const unsigned int flushed_id = lane_from >= 0 ? unsigned(lane_from) : current_extruder_id;
                        if (lane_from >= 0) {
                            const int toolhead = extruder_id < layer_toolheads.size() ? layer_toolheads[extruder_id] : lane_toolheads[extruder_id];
                            volume_to_wipe     = std::max(volume_to_wipe, Print::lane_change_flush(config, flushed_id, extruder_id, toolhead));
                        } else {
                            volume_to_wipe = wipe_volumes[current_extruder_id][extruder_id]; // total volume to wipe after this toolchange
                            volume_to_wipe *= config.flush_multiplier.get_at(0);
                        }
                        // Not all of that can be used for infill purging:
                        volume_to_wipe -= (float) config.filament_minimal_purge_on_wipe_tower.get_at(extruder_id);

                        // try to assign some infills/objects for the wiping:
                        volume_to_wipe = layer_tools.wiping_extrusions().mark_wiping_extrusions(print, flushed_id, extruder_id,
                                                                                                volume_to_wipe);

                        // add back the minimal amount toforce on the wipe tower:
                        volume_to_wipe += (float) config.filament_minimal_purge_on_wipe_tower.get_at(extruder_id);
                    }

                    // request a toolchange at the wipe tower with at least volume_to_wipe purging amount
                    wipe_tower.plan_toolchange((float) layer_tools.wipe_tower_print_z, (float) layer_tools.wipe_tower_layer_height,
                                               current_extruder_id, extruder_id, volume_to_wipe, moves);
                    current_extruder_id = extruder_id;
                    current_toolhead    = extruder_id < layer_toolheads.size() ? layer_toolheads[extruder_id] : -1;
                }
            }
            layer_tools.wiping_extrusions().ensure_perimeters_infills_order(print);
            if (&layer_tools == &data.tool_ordering.back() || (&layer_tools + 1)->wipe_tower_partitions == 0)
                break;
        }
    }

    // Generate the wipe tower layers.
    data.tool_changes.reserve(data.tool_ordering.layer_tools().size());
    wipe_tower.generate(data.tool_changes);
    data.depth             = wipe_tower.get_depth();
    data.width             = wipe_tower.width();
    data.z_and_depth_pairs = wipe_tower.get_z_and_depth_pairs();
    data.brim_width        = wipe_tower.get_brim_width();
    data.height            = wipe_tower.get_wipe_tower_height();
    data.bbx               = wipe_tower.get_bbx();
    data.rib_offset        = wipe_tower.get_rib_offset();

    // Unload the current filament over the purge tower.
    coordf_t layer_height = print.objects().front()->config().layer_height.value;
    bool generate_final_purge = true;
    if (data.tool_ordering.back().wipe_tower_partitions > 0) {
        // The wipe tower goes up to the last layer of the print.
        if (wipe_tower.layer_finished()) {
            // The wipe tower is printed to the top of the print and it has no space left for the final extruder purge.
            // Lift Z to the next layer.
            wipe_tower.set_layer(float(data.tool_ordering.back().print_z + layer_height), float(layer_height), 0, false,
                                 true);
        } else {
            // There is yet enough space at this layer of the wipe tower for the final purge.
        }
    } else if (config.single_extruder_multi_material) {
        // The tower stops below the last print layer, but a single-extruder MMU still has to unload the last
        // filament. Unload at the object's top layer so the nozzle doesn't descend into the part on its way
        // to the tower.
        wipe_tower.set_layer(float(data.tool_ordering.back().print_z), float(layer_height), 0, false, true);
    } else {
        // The wipe tower does not reach the last print layer and nothing needs unloading: without SEMM the
        // final purge only rams, with no retraction or parking, so it would just extrude in mid-air.
        // Skip final purge to avoid generating purge lines in mid-air.
        generate_final_purge = false;
    }
    data.final_purge = generate_final_purge
        ? Slic3r::make_unique<WipeTower::ToolChangeResult>(wipe_tower.tool_change((unsigned int)(-1)))
        : Slic3r::make_unique<WipeTower::ToolChangeResult>();

    data.used_filament         = wipe_tower.get_used_filament();
    data.number_of_toolchanges = wipe_tower.get_number_of_toolchanges();
    // Only a cone wall prints the stabilization cone, whatever cone angle the config holds.
    const float cone_angle = config.wipe_tower_wall_type.value == WipeTowerWallType::wtwCone ?
                                 static_cast<float>(config.wipe_tower_cone_angle.value) : 0.f;
    data.construct_mesh(wipe_tower.width(), wipe_tower.get_depth(),
                                     wipe_tower.get_wipe_tower_height(), wipe_tower.get_brim_width(),
                                     config.wipe_tower_wall_type.value == WipeTowerWallType::wtwRib,
                                     wipe_tower.get_rib_width(), wipe_tower.get_rib_length(),
                                     config.wipe_tower_fillet_wall.value, cone_angle);
    const Vec3d origin                      = print.get_plate_origin();
    // FakeWipeTower::pos is a bed-frame translation applied after rotation
    // (getFakeExtrusionPathsFromWipeTower2 rotates about the local origin), so the
    // tower-local rib offset must be rotated into the bed frame first.
    fake.rib_offset = Eigen::Rotation2Df(Geometry::deg2rad((float)config.wipe_tower_rotation_angle.value)) *
                                   wipe_tower.get_rib_offset();
    fake.set_fake_extrusion_data(wipe_tower.position() + fake.rib_offset, wipe_tower.width(), wipe_tower.get_wipe_tower_height(),
                                              config.initial_layer_print_height, data.depth,
                                              data.z_and_depth_pairs, data.brim_width,
                                              config.wipe_tower_rotation_angle, cone_angle,
                                              {scale_(origin.x()), scale_(origin.y())});
}

} // namespace

const PurgeTower &purge_tower(WipeTowerType type)
{
    static const Type1PurgeTower type1;
    static const Type2PurgeTower type2;
    return type == WipeTowerType::Type2 ? static_cast<const PurgeTower &>(type2) : type1;
}

} // namespace Slic3r
