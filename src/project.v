/*
 * Copyright (c) 2026 Equipo UTCJ - IEEE Open Silicon Bootcamp 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Gota: water-leak flag for a pulse-output water meter.
 *
 * The day is split into 96 intervals of 15 minutes. An interval is "wet" when
 * the meter gave at least one pulse in it. The chip keeps the last 96
 * intervals in a shift register and publishes how many of them were wet:
 *
 *   96 of 96  -> continuous leak (the water never stopped for a whole day)
 *   50 to 95  -> intermittent leak
 *
 * The count is not kept incrementally: after every interval the register is
 * rotated once around and its ones are counted again, so a corrupted counter
 * heals at the next interval. The same rotation is sent out bit by bit
 * (WIN_VALID / WIN_DATA) for a data logger.
 *
 * Teaching design. It cannot tell a leak from a legitimate continuous use
 * (evaporative cooler, drip irrigation).
 */

`default_nettype none

module tt_um_alan16523_gota (
    input  wire [7:0] ui_in,    // [0] pulse [1] clear [2] demo [3] units [4] raw [5] shut_en
    output wire [7:0] uo_out,   // [6:0] 7-segment a..g, [7] dp = flow seen in this interval
    input  wire [7:0] uio_in,   // not used
    output wire [7:0] uio_out,  // [0] pulse_db [1] warn [2] leak [3] close
                                // [4] tick [5] win_valid [6] win_data [7] heartbeat
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,      // 32768 Hz
    input  wire       rst_n
);

  localparam [6:0] N         = 7'd96;    // intervals in the window (24 h)
  localparam [9:0] SECS      = 10'd900;  // seconds per interval (15 min)
  localparam [3:0] WARN_TENS = 4'd5;     // 50 wet intervals or more: intermittent leak
  localparam [3:0] FULL_TENS = 4'd9;     // 96 wet intervals: continuous leak
  localparam [3:0] FULL_UNIT = 4'd6;

  // ---------------------------------------------------------------- reset
  reg [1:0] rst_sync;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) rst_sync <= 2'b00;
    else        rst_sync <= {rst_sync[0], 1'b1};
  wire rstn = rst_sync[1];

  // ------------------------------------------------------------ time base
  reg [14:0] pre;
  always @(posedge clk or negedge rstn)
    if (!rstn) pre <= 15'd0;
    else       pre <= pre + 15'd1;
  wire t256 = &pre[6:0];     // 256 Hz: debounce sampling
  wire t4   = &pre[12:0];    // 4 Hz: clear-button hold
  wire t1   = &pre[14:0];    // 1 Hz

  // --------------------------------------------------------------- inputs
  reg [1:0] pul_s, clr_s, dem_s, en_s, shw_s;
  always @(posedge clk or negedge rstn)
    if (!rstn) begin
      pul_s <= 2'b00; clr_s <= 2'b00; dem_s <= 2'b00; en_s <= 2'b00; shw_s <= 2'b00;
    end else begin
      pul_s <= {pul_s[0], ui_in[0]};
      clr_s <= {clr_s[0], ui_in[1]};
      dem_s <= {dem_s[0], ui_in[2]};
      en_s  <= {en_s[0],  ui_in[5]};
      shw_s <= ui_in[4:3];           // display selection only: one stage is enough
    end
  wire demo    = dem_s[1];
  wire shut_en = en_s[1];

  // Debounce: three equal samples at 256 Hz (about 12 ms) change the level.
  // The first level seen after reset only sets the starting point (pul_v), so
  // a meter that rests with its contact closed does not count as flow. The
  // history resets to 101, which is neither level: "low" needs three real samples.
  reg  [2:0] pul_h;
  reg        pul_d, pul_v;
  wire       pul_hi = (pul_h == 3'b111);
  wire       pul_lo = (pul_h == 3'b000);
  wire       pulse  = t256 & pul_hi & ~pul_d & pul_v;   // one clock per accepted pulse
  always @(posedge clk or negedge rstn)
    if (!rstn) begin pul_h <= 3'b101; pul_d <= 1'b0; pul_v <= 1'b0; end
    else if (t256) begin
      pul_h <= {pul_h[1:0], pul_s[1]};
      if (pul_hi)      begin pul_d <= 1'b1; pul_v <= 1'b1; end
      else if (pul_lo) begin pul_d <= 1'b0; pul_v <= 1'b1; end
    end

  // CLEAR must be held for about one second (four 4 Hz ticks).
  reg  [2:0] clr_h;
  wire       clr_evt = t4 & clr_s[1] & (clr_h == 3'd3);
  always @(posedge clk or negedge rstn)
    if (!rstn)                      clr_h <= 3'd0;
    else if (!clr_s[1])             clr_h <= 3'd0;
    else if (t4 & (clr_h != 3'd4))  clr_h <= clr_h + 3'd1;

  // ------------------------------------------------------- interval timer
  // Field mode: 900 s. Demo mode: 1 s (one day in 96 s).
  reg  [9:0] sec;
  wire       iv_end = t1 & (demo | (sec >= SECS - 10'd1));
  always @(posedge clk or negedge rstn)
    if (!rstn)                 sec <= 10'd0;
    else if (clr_evt | iv_end) sec <= 10'd0;
    else if (t1)               sec <= sec + 10'd1;

  // ------------------------------------------------- window and recount
  reg  [95:0] win;            // win[0] newest interval, win[95] oldest
  reg         wet;            // a pulse was seen in the interval in progress
  reg         busy;           // the window is rotating (recount or flush)
  reg         flush;          // the rotation feeds zeros: clears the window
  reg  [6:0]  pos;
  reg  [3:0]  cu, ct;         // count being built, BCD
  reg  [3:0]  units, tens;    // published count, BCD
  reg         leak, warn;     // published flags, written together with the count
  reg         tick;           // toggles every time an interval is recorded

  wire        fb      = win[95] & ~flush;
  wire        cu_nine = (cu == 4'd9);
  wire [3:0]  cu_n    = !fb ? cu : (cu_nine ? 4'd0 : cu + 4'd1);
  wire [3:0]  ct_n    = (fb & cu_nine) ? ct + 4'd1 : ct;
  wire        full_n  = (ct_n == FULL_TENS) & (cu_n == FULL_UNIT);

  always @(posedge clk or negedge rstn)
    if (!rstn) begin
      win <= 96'd0; wet <= 1'b0; busy <= 1'b0; flush <= 1'b0; pos <= 7'd0;
      cu <= 4'd0; ct <= 4'd0; units <= 4'd0; tens <= 4'd0;
      leak <= 1'b0; warn <= 1'b0; tick <= 1'b0;
    end else if (clr_evt) begin
      // CLEAR: the count and the flags drop now (so the shut-off order cannot
      // latch again), the window is flushed in the next 96 clock cycles and
      // the interval in progress is discarded.
      busy <= 1'b1; flush <= 1'b1; pos <= 7'd0;
      cu <= 4'd0; ct <= 4'd0; wet <= 1'b0;
      units <= 4'd0; tens <= 4'd0; leak <= 1'b0; warn <= 1'b0;
    end else begin
      if (pulse) wet <= 1'b1;
      if (busy) begin
        win <= {win[94:0], fb};
        cu  <= cu_n;
        ct  <= ct_n;
        pos <= pos + 7'd1;
        if (pos == N - 7'd1) begin
          busy <= 1'b0; flush <= 1'b0; pos <= 7'd0;
          units <= cu_n; tens <= ct_n;
          leak  <= full_n;
          warn  <= (ct_n >= WARN_TENS) & ~full_n;
        end
      end else if (iv_end) begin
        win   <= {win[94:0], wet};
        wet   <= pulse;              // a pulse on this very clock opens the new interval
        busy  <= 1'b1; flush <= 1'b0; pos <= 7'd0;
        cu <= 4'd0; ct <= 4'd0;
        tick  <= ~tick;
      end
    end

  // Shut-off order: latched on a continuous leak, released only by CLEAR.
  reg shut;
  always @(posedge clk or negedge rstn)
    if (!rstn)               shut <= 1'b0;
    else if (clr_evt)        shut <= 1'b0;
    else if (leak & shut_en) shut <= 1'b1;

  // -------------------------------------------------------------- outputs
  wire [3:0] digit = shw_s[0] ? units : tens;
  wire       raw   = shw_s[1] | shw_s[0];
  reg  [6:0] seg;
  always @(*) begin
    if (~raw & leak)      seg = 7'h71;      // F: fuga (continuous leak)
    else if (~raw & warn) seg = 7'h77;      // A: aviso (intermittent leak)
    else
      case (digit)
        4'd0: seg = 7'h3F;
        4'd1: seg = 7'h06;
        4'd2: seg = 7'h5B;
        4'd3: seg = 7'h4F;
        4'd4: seg = 7'h66;
        4'd5: seg = 7'h6D;
        4'd6: seg = 7'h7D;
        4'd7: seg = 7'h07;
        4'd8: seg = 7'h7F;
        4'd9: seg = 7'h6F;
        default: seg = 7'h40;               // -
      endcase
  end

  wire win_valid = busy & ~flush;

  assign uo_out  = {wet, seg};
  assign uio_out = {pre[14], win_valid & win[95], win_valid, tick,
                    shut & shut_en, leak, warn, pul_d};
  assign uio_oe  = 8'b1111_1111;

  wire _unused = &{ena, uio_in, ui_in[7:6], 1'b0};

endmodule
