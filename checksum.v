// Packet checksum stage: sums eight bytes plus a running total, then compares.
// Written as one long left-to-right sum, the way it reads most naturally.
module checksum (
    input clk,
    input [7:0] b0, b1, b2, b3, b4, b5, b6, b7,
    input [15:0] expected,
    input [15:0] seed,
    output reg [15:0] total,
    output reg ok,
    output parity
);
    wire [15:0] scaled;
    wire [15:0] sum;

    // total is a register and seed goes through a multiply-by-5 first,
    // so "scaled" arrives later than the raw bytes
    assign scaled = (seed << 2) + seed + total;
    assign sum = scaled + b0 + b1 + b2 + b3 + b4 + b5 + b6 + b7;
    assign parity = ^{b0, b1, b2, b3, b4, b5, b6, b7};

    always @(posedge clk) begin
        total <= sum;
        ok <= (sum == expected) && (b0 != 8'h00);
    end
endmodule
