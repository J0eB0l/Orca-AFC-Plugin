#ifndef slic3r_GUI_PrintOptionsDialog_hpp_
#define slic3r_GUI_PrintOptionsDialog_hpp_

#include <wx/panel.h>
#include <wx/event.h>
#include "libslic3r/CommonDefs.hpp"
#include "slic3r/GUI/DeviceCore/DevDefs.h"
#include <vector>
#include <string>
#include <wx/wx.h>
#include <wx/font.h>
#include <wx/colour.h>
#include <wx/string.h>
#include <wx/sizer.h>
#include <wx/dialog.h>

#include "GUI_Utils.hpp"
#include "wxExtensions.hpp"
#include "DeviceManager.hpp"
#include "Widgets/Button.hpp"
#include "Widgets/Label.hpp"
#include "Widgets/ComboBox.hpp"

// Previous definitions
class Button;
class SwitchBoard;
class MultiSwitchButton;
class LabeledCheckBox;

namespace Slic3r { namespace GUI {

class PrinterPartsDialog : public DPIDialog
{
protected:
    MachineObject* obj{ nullptr };

    ComboBox* nozzle_type_checkbox;
    ComboBox* nozzle_diameter_checkbox;

    Label*    nozzle_flow_type_label;
    ComboBox* nozzle_flow_type_checkbox;
    Label    *change_nozzle_tips;
    Button* m_wiki_link;
    Button* m_single_update_nozzle_button;
    Button* m_multiple_update_nozzle_button;

    ComboBox* multiple_left_nozzle_type_checkbox;
    ComboBox *multiple_left_nozzle_diameter_checkbox;
    ComboBox *multiple_left_nozzle_flow_checkbox;

    ComboBox *multiple_right_nozzle_type_checkbox;
    ComboBox *multiple_right_nozzle_diameter_checkbox;
    ComboBox *multiple_right_nozzle_flow_checkbox;

    Label *multiple_change_nozzle_tips;
    Button* multiple_wiki_link;

    wxPanel *single_panel;
    wxPanel *multiple_panel;

public:
    PrinterPartsDialog(wxWindow* parent);
    ~PrinterPartsDialog();

    void on_dpi_changed(const wxRect& suggested_rect) override;
    void update_machine_obj(MachineObject* obj_);
    bool Show(bool show) override;
    void UpdateNozzleInfo();

private:
    void  EnableEditing(bool enable);
    void  OnWikiClicked(wxMouseEvent& e);
    void  OnNozzleRefresh(wxCommandEvent& e);

    wxString GetString(NozzleType nozzle_type) const;
    wxString GetString(NozzleFlowType nozzle_flow_type) const;
  };


// Orca: Printer Parts for a printer agent that names its toolheads (MachineObject::agent_toolheads): each
// toolhead's nozzle type and size, which OK saves on the printer through the agent.
class AgentPartsDialog : public DPIDialog
{
public:
    AgentPartsDialog(wxWindow* parent, MachineObject* obj);

protected:
    void on_dpi_changed(const wxRect& suggested_rect) override;

private:
    struct Row
    {
        ComboBox*          type {nullptr};
        ComboBox*          diameter {nullptr};
        ComboBox*          flow {nullptr};
        std::vector<float> sizes; // the size box's choices, in order (0 unknown)
    };
    std::string      m_dev_id;
    std::vector<Row> m_rows;
    wxFlexGridSizer* m_grid {nullptr};
    Label*           m_tips {nullptr};
    void             apply();
    void             wrap_tips();
};

// Orca: the Calibration window for a printer agent that runs its own calibration (agent_calibration_gcode):
// it sends start_gcode, then shows the prompts the printer's console opens (MachineObject::agent_prompt),
// whose buttons send their G-code, until one closes.
class AgentPromptDialog : public DPIDialog
{
public:
    // start_gcode "" when the command it follows was sent another way (command_agent_flow_calibration())
    AgentPromptDialog(wxWindow* parent, MachineObject* obj, const std::string& start_gcode, const wxString& title = wxEmptyString);
    void update_prompt(MachineObject* obj);

protected:
    void on_dpi_changed(const wxRect& suggested_rect) override;

private:
    std::string                  m_dev_id;
    wxPanel*                     m_content {nullptr};
    int                          m_shown_id {0};
    void                         show_waiting(const MachineObject::AgentPrompt& prompt); // its status and console lines while it runs
    void                         show_prompt(const MachineObject::AgentPrompt& prompt);
    void                         show_finished(const std::vector<std::string>& errors,
                                               const std::vector<std::string>& notes); // what the printer answered and what went wrong, with OK
    void                         add_text(const wxString& text, const wxColour& colour = wxNullColour);
    void                         add_errors(const std::vector<std::string>& errors);
    void                         clear_content();
    void                         send(const std::string& gcode);
    void                         relayout();
};

class PrintOptionsDialog : public DPIDialog
{
protected:
    // settings
    wxScrolledWindow* m_scrollwindow;
    LabeledCheckBox* m_cb_first_layer;
    LabeledCheckBox* m_cb_ai_monitoring;
    LabeledCheckBox* m_cb_spaghetti_detection;
    LabeledCheckBox* m_cb_purgechutepileup_detection;
    LabeledCheckBox* m_cb_nozzleclumping_detection;
    LabeledCheckBox* m_cb_airprinting_detection;
    LabeledCheckBox* m_cb_plate_mark;
    LabeledCheckBox* m_cb_auto_recovery;
    LabeledCheckBox* m_cb_save_remote_print_file_to_storage;
    LabeledCheckBox* m_cb_sup_sound;
    LabeledCheckBox* m_cb_filament_tangle;
    LabeledCheckBox* m_cb_nozzle_blob;
    LabeledCheckBox* m_cb_open_door;
    // Firmware print-option toggles (each gated on a fun2 capability bit).
    LabeledCheckBox* m_cb_plate_align{nullptr};
    LabeledCheckBox* m_cb_fod_check{nullptr};
    LabeledCheckBox* m_cb_displacement_detection{nullptr};
    LabeledCheckBox* m_cb_purify_air_at_print_end{nullptr};
    LabeledCheckBox* m_cb_snapshot_enable{nullptr};
    Label* text_first_layer;
    Label* text_ai_detections;
    Label* text_ai_detections_caption;
    wxPanel          *ai_refine_panel;

    Label *           text_ai_monitoring_caption;
    Label* text_spaghetti_detection_caption0;
    Label* text_spaghetti_detection_caption1;
    Label*  text_purgechutepileup_detection_caption0;
    Label* text_purgechutepileup_detection_caption1;

    Label* text_nozzleclumping_detection_caption0;
    Label* text_nozzleclumping_detection_caption1;

    Label *text_airprinting_detection_caption0;
    Label *text_airprinting_detection_caption1;

    ComboBox *   ai_monitoring_level_list;
    ComboBox *spaghetti_detection_level_list;
    ComboBox* purgechutepileup_detection_level_list;
    ComboBox* nozzleclumping_detection_level_list;
    ComboBox* airprinting_detection_level_list;
    Label* text_plate_mark_caption;
    Label* text_save_remote_print_file_to_storage_explain;
    Label* text_nozzle_blob_caption;
    Label* text_plate_align_caption{nullptr};
    Label* text_fod_check_caption{nullptr};
    Label* text_displacement_detection_caption{nullptr};
    Label* text_purify_air_context{nullptr};
    Label* text_smart_nozzle_blob{nullptr};
    Label* text_smart_nozzle_blob_mode_desc{nullptr};
    SwitchBoard* open_door_switch_board;
    SwitchBoard* purify_air_switch_board{nullptr};
    MultiSwitchButton* m_smart_nozzle_blob_mode_switch{nullptr};
    
    wxBoxSizer* m_ai_detections_sizer{nullptr};
    wxBoxSizer* m_ai_monitoring_sizer{nullptr};
    wxBoxSizer* m_spaghetti_detection_sizer{nullptr};
    wxBoxSizer* m_purgechutepileup_detection_sizer{nullptr};
    wxBoxSizer* m_nozzleclumping_detection_sizer{nullptr};
    wxBoxSizer* m_airprinting_detection_sizer{nullptr};

    wxBoxSizer* m_plate_mark_sizer{nullptr};
    wxBoxSizer* m_first_layer_sizer{nullptr};
    wxBoxSizer* m_auto_recovery_sizer{nullptr};
    wxBoxSizer* m_save_remote_print_file_sizer{nullptr};
    wxBoxSizer* m_sup_sound_sizer{nullptr};
    wxBoxSizer* m_filament_tangle_sizer{nullptr};
    wxBoxSizer* m_nozzle_blob_sizer{nullptr};
    wxBoxSizer* m_purify_air_at_print_end_sizer{nullptr};
    wxBoxSizer* m_plate_align_sizer{nullptr};
    wxBoxSizer* m_fod_check_sizer{nullptr};
    wxBoxSizer* m_displacement_detection_sizer{nullptr};
    wxBoxSizer* m_smartnozzle_sizer{nullptr};
    wxBoxSizer* m_opendoor_sizer{nullptr};
    wxBoxSizer* m_snapshot_sizer{nullptr};
    wxBoxSizer* create_settings_group(wxWindow* parent);

    bool print_halt = false;

public:
    PrintOptionsDialog(wxWindow* parent);
    ~PrintOptionsDialog();
    void on_dpi_changed(const wxRect &suggested_rect) override;

    void update_ai_monitor_status();
     //refine printer function options
    void update_spaghetti_detection_status();
    void update_purgechutepileup_detection_status();
    void update_nozzleclumping_detection_status();
    void update_airprinting_detection_status();
    void update_purify_air_at_print_end(MachineObject *obj_);
    void update_smart_nozzle_blob_mode_desc(int selection);

    MachineObject *obj { nullptr };

    std::vector<int> last_stage_list_info;
    int              m_state{0};
    void             update_options(MachineObject *obj_);
    void             update_machine_obj(MachineObject *obj_);
    bool             Show(bool show) override;

    enum AiMonitorSensitivityLevel {
        LOW         = 0,
        MEDIUM      = 1,
        HIGH        = 2,
        LEVELS_NUM  = 3
    };
    wxString sensitivity_level_to_label_string(enum AiMonitorSensitivityLevel level);
    std::string sensitivity_level_to_msg_string(enum AiMonitorSensitivityLevel level);

    void set_ai_monitor_sensitivity(wxCommandEvent &evt);
    void set_spaghetti_detection_sensitivity(wxCommandEvent& evt);
    void set_purgechutepileup_detection_sensitivity(wxCommandEvent &evt);
    void set_nozzleclumping_detection_sensitivity(wxCommandEvent &evt);
    void set_airprinting_detection_sensitivity(wxCommandEvent &evt);

private:
    void UpdateOptionSavePrintFileToStorage(MachineObject *obj);
    void UpdateOptionOpenDoorCheck(MachineObject *obj);
    void UpdateOptionSnapshot(MachineObject *obj);
};

}} // namespace Slic3r::GUI

#endif
