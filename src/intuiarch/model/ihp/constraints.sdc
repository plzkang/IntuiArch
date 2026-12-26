create_clock -name core_clk -period $::env(PERIOD_NS) [get_ports clk]
set data_inputs [all_inputs -no_clock]
set_input_delay -max 0.4 -clock core_clk $data_inputs
set_input_delay -min 0.2 -clock core_clk $data_inputs
set_input_transition 0.05 $data_inputs
set_output_delay -max 0.4 -clock core_clk [all_outputs]
set_output_delay -min -0.02 -clock core_clk [all_outputs]
set_load 0.01 [all_outputs]
set_clock_uncertainty -setup 0.1 [get_clocks core_clk]
set_clock_uncertainty -hold 0.01 [get_clocks core_clk]
