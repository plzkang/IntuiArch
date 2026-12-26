# OpenSTA lists unloaded drivers too (e.g. unused complementary FF pins).
# Every net that actually drives another pin must have a complete RC model.
report_parasitic_annotation -report_unannotated > parasitic-coverage.rpt
set fd [open parasitic-coverage.rpt r]
set missing 0
set checked 0
set total -1
set partial -1
while {[gets $fd line] >= 0} {
    if {[regexp {^Found ([0-9]+) unannotated drivers} $line -> count]} {
        set total $count
    } elseif {[regexp {^Found ([0-9]+) partially unannotated drivers} $line -> count]} {
        set partial $count
    } elseif {[string trim $line] ne ""} {
        # Top-level input bits may be unused after constant propagation.
        set pin [sta::get_port_pin_error "unannotated driver" [string trim $line]]
        set net [$pin net]
        incr checked
        if {$net ne "" && $net ne "NULL"} {
            foreach other [get_pins -of_objects $net] {
                if {[$other is_load]} {
                    puts "MISSING_SPEF $line"
                    incr missing
                    break
                }
            }
        }
    }
}
close $fd
puts "SPEF_ANNOTATION unconnected=$checked loaded_missing=$missing partial=$partial"
if {$missing != 0 || $checked != $total || $partial != 0} {
    error "Incomplete SPEF annotation"
}
