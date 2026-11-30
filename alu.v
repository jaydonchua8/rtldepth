// Small ALU with a flag stage. The result mux is a ternary chain.
module alu (
    input clk,
    input [2:0] op,
    input [15:0] a, b,
    input [15:0] mask0, mask1, mask2, mask3,
    output reg [15:0] result,
    output reg zero,
    output reg hit
);
    wire [15:0] sum;
    wire [15:0] diff;
    wire [15:0] masked;
    wire [15:0] picked;
    wire less;

    assign sum = a + b;
    assign diff = a - b;
    assign less = a < b;
    // sum is the late operand here but it is written first
    assign masked = sum & mask0 & mask1 & mask2 & mask3;
    assign picked = (op == 3'd0) ? sum :
                    (op == 3'd1) ? diff :
                    (op == 3'd2) ? masked :
                    (op == 3'd3) ? (a ^ b) :
                    (op == 3'd4) ? {15'd0, less} :
                    (op == 3'd5) ? (a << 1) : ~a;

    always @(posedge clk) begin
        result <= picked;
        zero <= !picked;
        hit <= |(masked ^ diff ^ a ^ b ^ mask0);
    end
endmodule
