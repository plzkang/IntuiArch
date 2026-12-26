set tech $::env(PLATFORM)
read_liberty $tech/sg13g2_stdcell_typ_1p20V_25C.lib
foreach lib [lsort [glob $tech/RM_*_typ_1p20V_25C.lib]] {read_liberty $lib}
