set scripts [file join [file dirname [info script]] .. ihp]
source $scripts/liberty.tcl
read_lef $tech/sg13g2_tech.lef
read_lef $tech/sg13g2_stdcell.lef
foreach lef [lsort [glob $tech/RM_*.lef]] {read_lef $lef}
read_verilog mapped.v
link_design $::env(TOP)
source $scripts/constraints.sdc
set_max_transition 0.75 [current_design]
set_max_capacitance 0.12 [current_design]
set_max_fanout 6 [current_design]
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
        set width [expr {max($width, $w + 450)}]
        set height [expr {$height + $h + 120}]
    } else {
        set area [expr {$area + $w*$h}]
    }
}
# Bound the aspect ratio of large SRAM arrays. Use deterministic row-major order.
set cols [expr {max(1,int(ceil(sqrt(double($height)/max(1,$width)))))}]
set slot [expr {max(0,$width-450)+170}]
set width [expr {$width+($cols-1)*$slot}]
# Use a per-row maximum for unequal macro heights.
set height 0
set col 0
set row_height 0
foreach name [lsort $macros] {
    set master [[$block findInst $name] getMaster]
    set row_height [expr {max($row_height,double([$master getHeight])/$dbu)}]
    if {[incr col] == $cols} {
        set height [expr {$height+$row_height+120}]
        set row_height 0
        set col 0
    }
}
if {$col} {set height [expr {$height+$row_height+120}]}
set side [expr {ceil(sqrt($area/0.27))}]
set w [expr {max(170, $width, $side)}]
set h [expr {max(170, $height + $side)}]
initialize_floorplan -die_area [list 0 0 [expr {$w+50}] [expr {$h+50}]] \
    -core_area [list 25 25 [expr {$w+25}] [expr {$h+25}]] -site CoreSite
source $tech/make_tracks.tcl
source $tech/setRC.tcl
# Spread the free rows over the whole floorplan. The data pins of
# SG13 SRAMs occupy the south edge and require space for leaf cells.
set gap [expr {floor(double($side)/(1+ceil(double([llength $macros])/$cols)))}]
set y [expr {55+$gap}]
set row_height 0
set col 0
foreach name [lsort $macros] {
    set master [[$block findInst $name] getMaster]
    set x [expr {25+($w-$cols*$slot)/2+$col*$slot+($slot-double([$master getWidth])/$dbu)/2}]
    # Place every macro's pin edge six Metal2 tracks above a cell rail.
    # Nine Metal2 tracks span one 3.78 um site row.
    set aligned [expr {3.78*floor($y/3.78) + 6*0.42}]
    place_macro -macro_name $name -location [list $x $aligned] -orientation R0
    set row_height [expr {max($row_height,double([$master getHeight])/$dbu)}]
    if {[incr col] == $cols} {
        set y [expr {$y+$row_height+120+$gap}]
        set row_height 0
        set col 0
    }
}
if {[llength $macros]} {cut_rows -halo_width_x 4 -halo_width_y 4}
source $tech/global_connect.tcl
add_global_connection -net VDD -pin_pattern {^VDD(ARRAY)?!$} -power
add_global_connection -net VSS -pin_pattern {^VSS!$} -ground
global_connect
set pdn [open $tech/pdn.tcl r]
eval [string map [list "-connect_to_pads" ""] [read $pdn]]
close $pdn
if {[llength $macros]} {
    define_pdn_grid -macro -default -name sram -grid_over_pg_pins -halo {4 4 4 4}
    add_pdn_connect -grid sram -layers {Metal4 TopMetal1}
}
pdngen
set_routing_layers -signal Metal2-Metal5 -clock Metal3-Metal5
set_global_routing_layer_adjustment Metal2-Metal5 0.07
place_pins -hor_layers Metal3 -ver_layers Metal2
repair_tie_fanout sg13g2_tiehi/L_HI
repair_tie_fanout sg13g2_tielo/L_LO
set_placement_padding -global -left 1
global_placement -density 0.46
set_wire_rc -signal -resistance 0.00215 -capacitance 0.000212
estimate_parasitics -placement
repair_design -max_wire_length 340 -slew_margin 25 -cap_margin 30
detailed_placement
clock_tree_synthesis -buf_list {sg13g2_buf_2 sg13g2_buf_4 sg13g2_buf_8} -root_buf sg13g2_buf_8 \
    -sink_clustering_enable -sink_clustering_size 8 -sink_clustering_max_diameter 120 -macro_clustering_size 2 -macro_clustering_max_diameter 480 -sink_clustering_levels 2 \
    -distance_between_buffers 160 -branching_point_buffers_distance 60 \
    -repair_clock_nets -dont_use_dummy_load -apply_ndr none -obstruction_aware
set_propagated_clock [all_clocks]
# A separate source repeater for each dynamic macro input bounds
# capacitance at the terminal, including address and write mask pins.
set clock_index 0
foreach name [lsort $macros] {
  set inst [$block findInst $name]
  foreach input [$inst getITerms] {
    set terminal [[$input getMTerm] getName]
    if {[string match {A_DOUT*} $terminal]} {
        set net [$input getNet]
        if {$net eq "NULL" || [llength [$net getITerms]] < 2} {continue}
        lassign [$input getAvgXY] valid px py
        if {!$valid} {error "Missing SRAM output pin location"}
        set x [expr {double($px)/$dbu}]
        set y [expr {double($py)/$dbu-15-4*($clock_index%4)}]
        insert_buffer -buffer_cell sg13g2_buf_4 -net [get_nets -of_objects [get_pins $name/$terminal]] -buffer_name ramout[incr clock_index]_ -location [list $x $y]
        continue
    }
    if {![regexp {^A_(CLK|MEN|REN|WEN|ADDR|DIN|BM)} $terminal]} {continue}
    if {[$input getNet] eq "NULL"} {continue}
    set driving [[$input getNet] getFirstOutput]
    if {$driving ne "NULL" && [string match "sg13g2_tie*" [[[ $driving getInst] getMaster] getName]]} {continue}
    lassign [$input getAvgXY] valid px py
    if {!$valid} {error "Cannot place driver for $name/$terminal"}
    set x [expr {double($px)/$dbu}]
    set y [expr {double($py)/$dbu-10-4*($clock_index%4)}]
    set bufname ramleaf[incr clock_index]_
    set cell [expr {$terminal eq "A_CLK" ? "sg13g2_buf_8" : "sg13g2_buf_4"}]
    insert_buffer -buffer_cell $cell -load_pins [get_pins $name/$terminal] -buffer_name $bufname -location [list $x $y]
  }
}
detailed_placement
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.27 -max_buffer_percent 100
detailed_placement
estimate_parasitics -placement
repair_design -max_wire_length 320 -slew_margin 25 -cap_margin 30
detailed_placement
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.22 -max_buffer_percent 100
detailed_placement
estimate_parasitics -placement
repair_design -max_wire_length 320 -slew_margin 25 -cap_margin 30
detailed_placement
check_placement -verbose
global_connect
global_route -congestion_iterations 14 -allow_congestion -verbose
estimate_parasitics -global_routing
# Detailed routing and extracted STA, not estimates, decide pass/fail.
repair_design -slew_margin 15 -cap_margin 15 -max_wire_length 300 -reroute
detailed_placement
check_placement -verbose
global_connect
estimate_parasitics -global_routing
# Re-evaluate hold after the interconnect and clock detours become visible.
# Only the implementation margin is positive. Extracted STA is authoritative.
repair_timing -hold -hold_margin 0.18 -max_buffer_percent 100
detailed_placement
global_connect
repair_design -slew_margin 20 -cap_margin 25 -max_wire_length 270 -reroute
detailed_placement
check_placement -verbose
global_connect
estimate_parasitics -global_routing
report_check_types -violators -max_slew -max_capacitance -max_fanout
report_worst_slack -min
detailed_route -droute_end_iter 32 -output_drc drc.rpt -or_seed $::env(ROUTE_SEED) -verbose 1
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
