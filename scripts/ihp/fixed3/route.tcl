set scripts [file join [file dirname [info script]] .. ihp]
source $scripts/liberty.tcl
read_lef $tech/sg13g2_tech.lef
read_lef $tech/sg13g2_stdcell.lef
foreach lef [lsort [glob $tech/RM_*.lef]] {read_lef $lef}
read_verilog mapped.v
link_design $::env(TOP)
source $scripts/constraints.sdc
set_max_transition 0.75 [current_design]
set_max_capacitance 0.13 [current_design]
set_max_fanout 7 [current_design]
set block [ord::get_db_block]
set dbu [$block getDbUnitsPerMicron]
set macros {}
set width 0
set area 0
foreach inst [$block getInsts] {
    set master [$inst getMaster]
    set w [expr {double([$master getWidth])/$dbu}]
    set h [expr {double([$master getHeight])/$dbu}]
    if {[$master isBlock]} {
        lappend macros [$inst getName]
        set width [expr {max($width, $w + 450)}]
    } else {
        set area [expr {$area + $w*$h}]
    }
}
# Square core sized from the standard-cell sum and macro channels.
# For any RAM dimensions enumerate grids using the same aspect objective.
set slot [expr {max(0,$width-450)+170}]
set dimension [expr {max(170.0,sqrt($area/0.175))}]
set target 1.0e30
set count [llength $macros]
set cols 1
set gap 0
set h [set w [expr {ceil($dimension)}]]
for {set n 1} {$n <= $count} {incr n} {
    set grid_w [expr {$width+($n-1)*$slot}]
    set grid_h 0.0
    set placed 0
    set row_max 0.0
    foreach name [lsort $macros] {
        set master [[$block findInst $name] getMaster]
        set row_max [expr {max($row_max,double([$master getHeight])/$dbu)}]
        if {[incr placed] == $n} {
            set grid_h [expr {$grid_h+$row_max+120}]
            set row_max 0.0
            set placed 0
        }
    }
    if {$placed} {set grid_h [expr {$grid_h+$row_max+120}]}
    set rows [expr {ceil(double($count)/$n)}]
    set footprint [expr {$grid_w*$grid_h+$dimension*$dimension}]
    set min_h [expr {$grid_h+80*($rows+1)}]
    set cand_w [expr {ceil(max($grid_w,min(sqrt($footprint),$footprint/$min_h)))}]
    set cand_h [expr {ceil(max($min_h,$footprint/$cand_w))}]
    set cost [expr {max($cand_w,$cand_h)+0.25*min($cand_w,$cand_h)}]
    if {$cost<$target} {
        set target $cost
        set w $cand_w
        set h $cand_h
        set cols $n
        set gap [expr {floor(($h-$grid_h)/($rows+1))}]
    }
}
# Distribute extra width evenly between the edge and interior channels.
set spare [expr {max(0.0,$w-$width-($cols-1)*$slot)}]
set pitch [expr {$slot+$spare/($cols+1.0)}]
# A site search covering a macro width lets leaf cells reach a legal channel.
set search_x [expr {int(ceil(max(240.0,$slot)))}]
set search_y [expr {int(ceil(max(378.0,$slot)))}]
proc legalize {} {
  global search_x search_y
  if {[catch {detailed_placement -max_displacement [list $search_x $search_y]} reason options]} {
      if {[string match "*DPL-0701*" $reason]} {error "Unable to place cells: $reason"}
      return -options $options $reason
  }
}
initialize_floorplan -die_area [list 0 0 [expr {$w+50}] [expr {$h+50}]] \
    -core_area [list 25 25 [expr {$w+25}] [expr {$h+25}]] -site CoreSite
source $tech/make_tracks.tcl
source $tech/setRC.tcl
# Spread the free rows over the whole floorplan. The data pins of
# SG13 SRAMs occupy the south edge and require space for leaf cells.
set y [expr {55+$gap}]
set row_height 0
set col 0
foreach name [lsort $macros] {
    set master [[$block findInst $name] getMaster]
    set x [expr {25+($w-($cols-1)*$pitch-double([$master getWidth])/$dbu)/2+$col*$pitch}]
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
    # Join the vertical SRAM M4 ports to the vertical top-metal pair
    # with horizontal straps over both the array and periphery domains.
    add_pdn_stripe -grid sram -layer Metal5 -width 1.68 -pitch 37.8 -spacing 5.88 -offset 12.6 -starts_with POWER
    add_pdn_connect -grid sram -layers {Metal4 Metal5}
    add_pdn_connect -grid sram -layers {Metal5 TopMetal1}
}
pdngen
set_routing_layers -signal Metal2-Metal5 -clock Metal3-Metal5
set_global_routing_layer_adjustment Metal2-Metal5 0.07
repair_tie_fanout sg13g2_tiehi/L_HI
repair_tie_fanout sg13g2_tielo/L_LO
set_placement_padding -global -left 1
# Estimate locations first to bring wide I/O buses near their logic.
global_placement -skip_io -density 0.28 -pad_left 1 -overflow 0.2
place_pins -hor_layers Metal3 -ver_layers Metal2 -min_distance 4 -min_distance_in_tracks
global_placement -density 0.28 -routability_driven -pad_left 1
set_wire_rc -signal -resistance 0.00215 -capacitance 0.000212
estimate_parasitics -placement
repair_design -slew_margin 15 -cap_margin 18
legalize
clock_tree_synthesis -buf_list {sg13g2_buf_2 sg13g2_buf_4 sg13g2_buf_8} -root_buf sg13g2_buf_8 \
    -sink_clustering_enable -sink_clustering_size 8 -sink_clustering_max_diameter 120 -macro_clustering_size 2 -macro_clustering_max_diameter 480 -sink_clustering_levels 2 \
    -distance_between_buffers 160 -branching_point_buffers_distance 60 \
    -repair_clock_nets -dont_use_dummy_load -apply_ndr none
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
legalize
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.27 -max_buffer_percent 100
legalize
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.22 -max_buffer_percent 100
legalize
estimate_parasitics -placement
repair_design -slew_margin 15 -cap_margin 18
legalize
check_placement -verbose
global_connect
global_route -congestion_iterations 16 -allow_congestion -verbose
estimate_parasitics -global_routing
# Detailed routing and extracted STA, not estimates, decide pass/fail.
repair_design -slew_margin 15 -cap_margin 15 -reroute
legalize
check_placement -verbose
global_connect
estimate_parasitics -global_routing
# Re-evaluate hold after the interconnect and clock detours become visible.
# Only the implementation margin is positive. Extracted STA is authoritative.
repair_timing -hold -hold_margin 0.27 -max_buffer_percent 100
legalize
global_connect
repair_design -slew_margin 15 -cap_margin 18 -reroute
legalize
check_placement -verbose
global_connect
estimate_parasitics -global_routing
report_check_types -violators -max_slew -max_capacitance -max_fanout
report_worst_slack -min
detailed_route -droute_end_iter 32 -output_drc drc.rpt -or_seed $::env(ROUTE_SEED) -verbose 1
if {![design_is_routed]} {error "incomplete routing"}
foreach supply {VDD VSS} {
    if {![check_power_grid -net $supply]} {error "Design has violations on supply $supply"}
    puts "INTUIARCH_CONNECTED $supply"
}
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
