`timescale 1ns/1ps
module sg13g2_diag(input clk, input [0:3] D, output [3:0] Q);
 assign Q = D;
endmodule
module gate(input clk, input [0:3] D, output [3:0] Q);
 sg13g2_diag leaf(clk,D,Q);
endmodule
module tb;
 reg clk=0;
 reg [0:3] D=4'bzzxx;
 wire [3:0] Q;
 gate dut(clk,D,Q);
 always #5 clk=~clk;
 initial begin
    $dumpfile("base.vcd");
    $dumpvars(2,tb.dut);
    #40 D=4'b011z;
    #2.25 D=4'b10zx;
    #2.5 D=4'b0011;
    #0 D=4'b0100;
    #5.25 D=4'b01zz;
    #10 D=4'bz011;
    #10 D=4'bxxxx;
    #15 $finish(0);
 end
endmodule
