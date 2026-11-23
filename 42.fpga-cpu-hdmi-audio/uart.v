`ifndef _uart_v_
`define _uart_v_

`default_nettype none

/*
  * This module is designed a 3 Mbaud serial port.
  * This is the highest data rate supported by
  * the popular FT232 USB-to-serial chip.
  *
  * Copyright (C) 2009 Micah Dowty
  *           (C) 2018 Trammell Hudson
  *
  * Permission is hereby granted, free of charge, to any person obtaining a copy
  * of this software and associated documentation files (the "Software"), to deal
  * in the Software without restriction, including without limitation the rights
  * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  * copies of the Software, and to permit persons to whom the Software is
  * furnished to do so, subject to the following conditions:
  *
  * The above copyright notice and this permission notice shall be included in
  * all copies or substantial portions of the Software.
  *
  * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
  * THE SOFTWARE.
  */
// Genera un pulso medio exactamente a TICK_HZ sin exigir que CLOCK_HZ/TICK_HZ
// sea entero. El acumulador reparte los ciclos sobrantes (a 50 MHz y 3 Mbaud,
// TX alterna 16/17 ciclos; RX x4, 4/5), en vez de acumular error de fase.
module baud_tick #(
    parameter integer CLOCK_HZ = 50_000_000,
    parameter integer TICK_HZ = 250_000
) (
    input wire clk,
    input wire reset,
    output reg tick
);
  reg [31:0] phase;

  generate
    if (TICK_HZ <= 0 || TICK_HZ >= CLOCK_HZ) begin : g_rate_check
      BAUD_tick_rate_must_be_between_zero_and_clock guard ();
    end
  endgenerate

  always @(posedge clk) begin
    if (reset) begin
      phase <= 32'd0;
      tick <= 1'b0;
    end else if (phase >= CLOCK_HZ - TICK_HZ) begin
      phase <= phase + TICK_HZ - CLOCK_HZ;
      tick <= 1'b1;
    end else begin
      phase <= phase + TICK_HZ;
      tick <= 1'b0;
    end
  end
endmodule

module uart_tx (
    input clk,
    input reset,
    output serial,
    output reg ready,
    input [7:0] data,
    input data_strobe
);

  parameter integer CLOCK_HZ = 50_000_000;
  parameter integer BAUD_HZ = 250_000;

  wire baud_x1;

  baud_tick #(
      .CLOCK_HZ(CLOCK_HZ), .TICK_HZ(BAUD_HZ)
  ) baud_x1_div (
      .clk  (clk),
      .reset(reset),
      .tick (baud_x1)
  );

  reg [7+1+1:0] shiftreg;
  reg           serial_r;

  assign serial = !serial_r;

  always @(posedge clk)
    if (reset) begin
      shiftreg <= 0;
      serial_r <= 0;
      ready <= 1;
    end else if (data_strobe && ready) begin
      shiftreg <= {
        1'b1,  // stop bit
        data,
        1'b0  // start bit (inverted)
      };
      ready <= 0;
    end else if (baud_x1) begin
      if (shiftreg == 0) begin
        /* Idle state is idle high, serial_r is inverted */
        serial_r <= 0;
        ready <= 1;
      end else begin
        serial_r <= !shiftreg[0];
      end

      // shift the output register down
      shiftreg <= {1'b0, shiftreg[7+1+1:1]};
    end else begin
      ready <= (shiftreg == 0);
    end
endmodule

module uart_rx (
    input clk,
    input reset,
    input serial,
    output [7:0] data,
    output reg data_strobe
);

  parameter integer CLOCK_HZ = 50_000_000;
  parameter integer BAUD_HZ = 250_000;

  wire baud_x4;

  baud_tick #(
      .CLOCK_HZ(CLOCK_HZ), .TICK_HZ(BAUD_HZ * 4)
  ) baud_x4_div (
      .clk  (clk),
      .reset(reset),
      .tick (baud_x4)
  );

  // Clock crossing into clk domain
  reg [1:0] serial_buf;
  wire serial_sync = serial_buf[1];

  always @(posedge clk) begin
    if (reset) begin
      serial_buf <= 2'b11;
    end else begin
      serial_buf <= {serial_buf[0], serial};
    end
  end

  /*
    * State machine: Four clocks per bit, 10 total bits.
    */
  reg  [8:0] shiftreg;
  reg  [5:0] state;
  wire [3:0] bit_count = state[5:2];
  wire [1:0] bit_phase = state[1:0];
  wire       sampling_phase = (bit_phase == 1);
  wire       start_bit = (bit_count == 0 && sampling_phase);
  wire       stop_bit = (bit_count == 9 && sampling_phase);
  wire       waiting_for_start = (state == 0 && serial_sync == 1);
  wire       error = ((start_bit && serial_sync == 1) || (stop_bit && serial_sync == 0));

  assign data = shiftreg[7:0];

  always @(posedge clk or posedge reset)
    if (reset) begin
      shiftreg <= 0;
      state <= 0;
      data_strobe <= 0;
    end else if (baud_x4) begin
      if (waiting_for_start || error || stop_bit) begin
        state <= 0;
      end else begin
        state <= state + 1;
      end

      if (bit_phase == 1) begin
        shiftreg <= {serial_sync, shiftreg[8:1]};
      end

      data_strobe <= stop_bit && !error;
    end else begin
      data_strobe <= 0;
    end
endmodule

module uart (
    input clk,
    input reset,
    // Physical interface
    input serial_rxd,
    output serial_txd,
    // Logical interface
    output [7:0] rxd,
    output rxd_strobe,
    input [7:0] txd,
    input txd_strobe,
    output txd_ready
);

  parameter integer CLOCK_HZ = 50_000_000;
  parameter integer BAUD_HZ = 250_000;

  uart_rx #(
      .CLOCK_HZ(CLOCK_HZ), .BAUD_HZ(BAUD_HZ)
  ) rx (
      .clk(clk),
      .reset(reset),
      .serial(serial_rxd),
      .data_strobe(rxd_strobe),
      .data(rxd)
  );

  uart_tx #(
      .CLOCK_HZ(CLOCK_HZ), .BAUD_HZ(BAUD_HZ)
  ) tx (
      .clk(clk),
      .reset(reset),
      .serial(serial_txd),
      .data(txd),
      .data_strobe(txd_strobe),
      .ready(txd_ready)
  );
endmodule

`default_nettype wire

`endif


