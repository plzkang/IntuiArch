set scripts [file dirname [info script]]
source $scripts/liberty.tcl
read_lef $tech/sg13g2_tech.lef
read_lef $tech/sg13g2_stdcell.lef
foreach lef [lsort [glob $tech/RM_*.lef]] {read_lef $lef}
read_verilog mapped.v
link_design $::env(TOP)
source $scripts/constraints.sdc
set block [ord::get_db_block]
set dbu [$block getDbUnitsPerMicron]
set macros {}
set width 0
set height 0
set area 0
foreach inst [$block getInsts] {
    set master [$inst getMaster]
    set w [expr {double([$master getWidth])/$dbu}]
    set h [expr {double([$master getHeight])/$dbu}]
    if {[$master isBlock]} {
        lappend macros [$inst getName]
        set width [expr {max($width, $w + 120)}]
        set height [expr {$height + $h + 55}]
    } else {
        set area [expr {$area + $w*$h}]
    }
}
set side [expr {ceil(sqrt($area/0.27))}]
set w [expr {max(170, $width, $side)}]
set h [expr {max(170, $height + $side)}]
initialize_floorplan -die_area [list 0 0 [expr {$w+50}] [expr {$h+50}]] \
    -core_area [list 25 25 [expr {$w+25}] [expr {$h+25}]] -site CoreSite
source $tech/make_tracks.tcl
source $tech/setRC.tcl
set y 55
foreach name [lsort $macros] {
    set master [[$block findInst $name] getMaster]
    set x [expr {25+($w-double([$master getWidth])/$dbu)/2}]
    place_macro -macro_name $name -location [list $x $y] -orientation R0
    set y [expr {$y+double([$master getHeight])/$dbu+55}]
}
source $tech/global_connect.tcl
add_global_connection -net VDD -pin_pattern {^VDD(ARRAY)?!$} -power
add_global_connection -net VSS -pin_pattern {^VSS!$} -ground
global_connect
set pdn [open $tech/pdn.tcl r]
eval [string map [list "-connect_to_pads" ""] [read $pdn]]
close $pdn
if {[llength $macros]} {
    define_pdn_grid -macro -default -name sram -grid_over_pg_pins -halo {0 0 0 0}
    add_pdn_connect -grid sram -layers {Metal4 TopMetal1}
}
pdngen
set_routing_layers -signal Metal2-Metal5 -clock Metal3-Metal5
set_global_routing_layer_adjustment Metal2-Metal5 0.25
place_pins -hor_layers Metal3 -ver_layers Metal2
repair_tie_fanout sg13g2_tiehi/L_HI
repair_tie_fanout sg13g2_tielo/L_LO
global_placement -density 0.55
estimate_parasitics -placement
repair_design -slew_margin 15 -cap_margin 15
detailed_placement
clock_tree_synthesis -buf_list {sg13g2_buf_2 sg13g2_buf_4 sg13g2_buf_8} -root_buf sg13g2_buf_8
set_propagated_clock [all_clocks]
detailed_placement
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.04 -max_buffer_percent 100
detailed_placement
check_placement -verbose
global_connect
global_route -congestion_iterations 40
estimate_parasitics -global_routing
detailed_route -output_drc drc.rpt -or_seed $::env(ROUTE_SEED) -verbose 0
if {![design_is_routed]} {error "incomplete routing"}
write_def routed.def
write_verilog netlist.v
define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file $tech/IHP_rcx_patterns.rules
write_spef parasitics.spef
set block [ord::get_db_block]
set area 0.0
set scale [$block getDbUnitsPerMicron]
set count 0
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  if {[string match FILLCELL* [$master getName]]} {continue}
  set area [expr {$area + double([$master getWidth])*[$master getHeight]/($scale*$scale)}]
  incr count
}
set output [open area.rpt w]
puts $output "macros [llength $macros]"
puts $output "cells $count"
puts $output "area_um2 $area"
close $output
puts "INTUIARCH_ROUTED"
