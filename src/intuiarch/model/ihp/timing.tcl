# Independent OpenSTA analysis of the extracted routed netlist.
source [file join [file dirname [info script]] liberty.tcl]
read_verilog netlist.v
link_design $::env(TOP)
source [file join [file dirname [info script]] constraints.sdc]
set_propagated_clock [all_clocks]
read_spef parasitics.spef
if {![info exists ::env(FAMILY)]} {source [file join [file dirname [info script]] parasitics.tcl]}
puts "CHECK_CONSTRAINTS"
set checked [check_setup -verbose]
puts "COVERAGE_OK $checked"
report_checks -path_delay min_max -digits 6
report_worst_slack -max -digits 6
report_worst_slack -min -digits 6
report_check_types -violators -max_slew -max_capacitance -max_fanout -min_pulse_width -min_period -digits 6
if {[info exists ::env(FAMILY)]} {
    set name $::env(FAMILY)
    read_saif -scope dut $name.saif
    report_activity_annotation -report_unannotated > $name.activity.rpt
    report_power -digits 9 > $name.power.rpt
}
puts "INTUIARCH_STA_DONE"
