yosys -import
set lib $::env(PLATFORM)/sg13g2_stdcell_typ_1p20V_25C.lib
read_liberty -lib $lib
read_verilog -lib sram.v
read_verilog -sv design.sv
synth -top $::env(TOP) -flatten -noabc
dfflibmap -liberty $lib
abc -liberty $lib
hilomap -hicell sg13g2_tiehi L_HI -locell sg13g2_tielo L_LO
splitnets
yosys rename -hide c:*
yosys rename -enumerate
insbuf -buf sg13g2_buf_1 A X
clean
check -assert
stat -liberty $lib
write_verilog -noattr -noexpr -nohex -nodec mapped.v
design -reset
read_liberty -ignore_miss_func $lib
write_verilog -noattr -nohex cells.v
