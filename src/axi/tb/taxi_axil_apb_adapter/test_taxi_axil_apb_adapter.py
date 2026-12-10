#!/usr/bin/env python
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""

Copyright (c) 2020-2025 FPGA Ninja, LLC

Authors:
- Alex Forencich

"""

import itertools
import logging
import os
import random

import cocotb_test.simulator
import pytest

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer

from cocotbext.axi import AxiLiteBus, AxiLiteMaster, ApbBus, ApbRam


class TB(object):
    def __init__(self, dut):
        self.dut = dut

        self.log = logging.getLogger("cocotb.tb")
        self.log.setLevel(logging.DEBUG)

        cocotb.start_soon(Clock(dut.clk, 10, units="ns").start())

        self.axil_master = AxiLiteMaster(AxiLiteBus.from_entity(dut.s_axil), dut.clk, dut.rst)
        self.apb_ram = ApbRam(ApbBus.from_entity(dut.m_apb), dut.clk, dut.rst, size=2**16)

    def set_idle_generator(self, generator=None):
        if generator:
            self.axil_master.write_if.aw_channel.set_pause_generator(generator())
            self.axil_master.write_if.w_channel.set_pause_generator(generator())
            self.axil_master.read_if.ar_channel.set_pause_generator(generator())

    def set_backpressure_generator(self, generator=None):
        if generator:
            self.axil_master.write_if.b_channel.set_pause_generator(generator())
            self.axil_master.read_if.r_channel.set_pause_generator(generator())
            self.apb_ram.set_pause_generator(generator())

    async def cycle_reset(self):
        self.dut.rst.setimmediatevalue(0)
        await RisingEdge(self.dut.clk)
        await RisingEdge(self.dut.clk)
        self.dut.rst.value = 1
        await RisingEdge(self.dut.clk)
        await RisingEdge(self.dut.clk)
        self.dut.rst.value = 0
        await RisingEdge(self.dut.clk)
        await RisingEdge(self.dut.clk)


def cycle_pause():
    return itertools.cycle([1, 1, 1, 0])


@cocotb.test()
@cocotb.parametrize(
    ("idle_inserter", [None, cycle_pause]),
    ("backpressure_inserter", [None, cycle_pause]),
)
async def run_test_write(dut, idle_inserter=None, backpressure_inserter=None):

    tb = TB(dut)

    byte_lanes = tb.axil_master.write_if.byte_lanes

    await tb.cycle_reset()

    tb.set_idle_generator(idle_inserter)
    tb.set_backpressure_generator(backpressure_inserter)

    for length in range(1, byte_lanes*2):
        for offset in range(byte_lanes):
            tb.log.info("length %d, offset %d", length, offset)
            addr = offset+0x1000
            test_data = bytearray([x % 256 for x in range(length)])

            tb.apb_ram.write(addr-128, b'\xaa'*(length+256))

            await tb.axil_master.write(addr, test_data)

            tb.log.debug("%s", tb.apb_ram.hexdump_str((addr & ~0xf)-16, (((addr & 0xf)+length-1) & ~0xf)+48))

            assert tb.apb_ram.read(addr, length) == test_data
            assert tb.apb_ram.read(addr-1, 1) == b'\xaa'
            assert tb.apb_ram.read(addr+length, 1) == b'\xaa'

    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)


@cocotb.test()
@cocotb.parametrize(
    ("idle_inserter", [None, cycle_pause]),
    ("backpressure_inserter", [None, cycle_pause]),
)
async def run_test_read(dut, idle_inserter=None, backpressure_inserter=None):

    tb = TB(dut)

    byte_lanes = tb.axil_master.write_if.byte_lanes

    await tb.cycle_reset()

    tb.set_idle_generator(idle_inserter)
    tb.set_backpressure_generator(backpressure_inserter)

    for length in range(1, byte_lanes*2):
        for offset in range(byte_lanes):
            tb.log.info("length %d, offset %d", length, offset)
            addr = offset+0x1000
            test_data = bytearray([x % 256 for x in range(length)])

            tb.apb_ram.write(addr, test_data)

            data = await tb.axil_master.read(addr, length)

            assert data.data == test_data

    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)


@cocotb.test()
@cocotb.parametrize(
    ("idle_inserter", [None, cycle_pause]),
    ("backpressure_inserter", [None, cycle_pause]),
)
async def run_stress_test(dut, idle_inserter=None, backpressure_inserter=None):

    tb = TB(dut)

    await tb.cycle_reset()

    tb.set_idle_generator(idle_inserter)
    tb.set_backpressure_generator(backpressure_inserter)

    async def worker(master, offset, aperture, count=16):
        for k in range(count):
            length = random.randint(1, min(32, aperture))
            addr = offset+random.randint(0, aperture-length)
            test_data = bytearray([x % 256 for x in range(length)])

            await Timer(random.randint(1, 100), 'ns')

            await master.write(addr, test_data)

            await Timer(random.randint(1, 100), 'ns')

            data = await master.read(addr, length)
            assert data.data == test_data

    workers = []

    for k in range(16):
        workers.append(cocotb.start_soon(worker(tb.axil_master, k*0x1000, 0x1000, count=16)))

    while workers:
        await workers.pop(0).join()

    await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)


@cocotb.test()
async def run_test_resp_stability_backpressure(dut):
    """Verify BRESP/RRESP/RDATA stability under BREADY=0/RREADY=0 and write PSLVERR."""
    cocotb.start_soon(Clock(dut.clk, 10, units="ns").start())

    dut.rst.value = 1
    dut.s_axil.awaddr.value = 0
    dut.s_axil.awprot.value = 0
    dut.s_axil.awuser.value = 0
    dut.s_axil.awvalid.value = 0
    dut.s_axil.wdata.value = 0
    dut.s_axil.wstrb.value = (1 << len(dut.s_axil.wstrb)) - 1
    dut.s_axil.wuser.value = 0
    dut.s_axil.wvalid.value = 0
    dut.s_axil.bready.value = 0
    dut.s_axil.araddr.value = 0
    dut.s_axil.arprot.value = 0
    dut.s_axil.aruser.value = 0
    dut.s_axil.arvalid.value = 0
    dut.s_axil.rready.value = 0
    dut.m_apb.pready.value = 1
    dut.m_apb.prdata.value = 0
    dut.m_apb.pslverr.value = 0
    dut.m_apb.pruser.value = 0
    dut.m_apb.pbuser.value = 0

    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await RisingEdge(dut.clk)

    async def apb_responder():
        mask = (1 << len(dut.m_apb.prdata)) - 1
        while True:
            await RisingEdge(dut.clk)
            if int(dut.m_apb.psel.value):
                paddr = int(dut.m_apb.paddr.value)
                dut.m_apb.pready.value = 1
                dut.m_apb.pslverr.value = 1 if (paddr & 0x10) else 0
                dut.m_apb.prdata.value = (0xA5A5A5A5 if (paddr & 0x10) else 0x5A5A5A5A) & mask
            else:
                dut.m_apb.pslverr.value = 0

    cocotb.start_soon(apb_responder())

    # Case 1: Write to error addr (PSLVERR=1), hold BREADY=0, issue concurrent Read (PSLVERR=0)
    dut.s_axil.awaddr.value = 0x0010
    dut.s_axil.awvalid.value = 1
    dut.s_axil.wdata.value = 0x1234 & ((1 << len(dut.s_axil.wdata)) - 1)
    dut.s_axil.wvalid.value = 1
    dut.s_axil.bready.value = 0

    while not (int(dut.s_axil.awready.value) and int(dut.s_axil.wready.value)):
        await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    dut.s_axil.awvalid.value = 0
    dut.s_axil.wvalid.value = 0

    while not int(dut.s_axil.bvalid.value):
        await RisingEdge(dut.clk)

    assert int(dut.s_axil.bresp.value) == 2

    dut.s_axil.araddr.value = 0x0000
    dut.s_axil.arvalid.value = 1
    dut.s_axil.rready.value = 0

    for _ in range(16):
        await RisingEdge(dut.clk)
        assert int(dut.s_axil.bvalid.value) == 1
        assert int(dut.s_axil.bresp.value) == 2
        if int(dut.s_axil.arready.value):
            dut.s_axil.arvalid.value = 0
        if int(dut.s_axil.rvalid.value):
            break

    assert int(dut.s_axil.rvalid.value) == 1
    assert int(dut.s_axil.rresp.value) == 0
    assert int(dut.s_axil.bresp.value) == 2

    dut.s_axil.bready.value = 1
    dut.s_axil.rready.value = 1
    await RisingEdge(dut.clk)
    dut.s_axil.bready.value = 0
    dut.s_axil.rready.value = 0
    await RisingEdge(dut.clk)

    # Case 2: Read from error addr (PSLVERR=1), hold RREADY=0, issue concurrent Write (PSLVERR=0)
    dut.s_axil.araddr.value = 0x0010
    dut.s_axil.arvalid.value = 1
    dut.s_axil.rready.value = 0
    while not int(dut.s_axil.arready.value):
        await RisingEdge(dut.clk)
    await RisingEdge(dut.clk)
    dut.s_axil.arvalid.value = 0

    while not int(dut.s_axil.rvalid.value):
        await RisingEdge(dut.clk)

    saved_rdata = int(dut.s_axil.rdata.value)
    assert int(dut.s_axil.rresp.value) == 2

    dut.s_axil.awaddr.value = 0x0000
    dut.s_axil.awvalid.value = 1
    dut.s_axil.wdata.value = 0x5678 & ((1 << len(dut.s_axil.wdata)) - 1)
    dut.s_axil.wvalid.value = 1
    dut.s_axil.bready.value = 0

    for _ in range(16):
        await RisingEdge(dut.clk)
        assert int(dut.s_axil.rvalid.value) == 1
        assert int(dut.s_axil.rresp.value) == 2
        assert int(dut.s_axil.rdata.value) == saved_rdata
        if int(dut.s_axil.awready.value) and int(dut.s_axil.wready.value):
            dut.s_axil.awvalid.value = 0
            dut.s_axil.wvalid.value = 0
        if int(dut.s_axil.bvalid.value):
            break

    assert int(dut.s_axil.bvalid.value) == 1
    assert int(dut.s_axil.bresp.value) == 0


# cocotb-test

tests_dir = os.path.abspath(os.path.dirname(__file__))
rtl_dir = os.path.abspath(os.path.join(tests_dir, '..', '..', 'rtl'))
lib_dir = os.path.abspath(os.path.join(tests_dir, '..', '..', 'lib'))
taxi_src_dir = os.path.abspath(os.path.join(lib_dir, 'taxi', 'src'))


def process_f_files(files):
    lst = {}
    for f in files:
        if f[-2:].lower() == '.f':
            with open(f, 'r') as fp:
                l = fp.read().split()
            for f in process_f_files([os.path.join(os.path.dirname(f), x) for x in l]):
                lst[os.path.basename(f)] = f
        else:
            lst[os.path.basename(f)] = f
    return list(lst.values())


@pytest.mark.parametrize("apb_data_w", [8, 16, 32])
@pytest.mark.parametrize("axil_data_w", [8, 16, 32])
def test_taxi_axil_apb_adapter(request, axil_data_w, apb_data_w):
    dut = "taxi_axil_apb_adapter"
    module = os.path.splitext(os.path.basename(__file__))[0]
    toplevel = module

    verilog_sources = [
        os.path.join(tests_dir, f"{toplevel}.sv"),
        os.path.join(rtl_dir, f"{dut}.sv"),
        os.path.join(rtl_dir, "taxi_axil_if.sv"),
        os.path.join(taxi_src_dir, "apb", "rtl", "taxi_apb_if.sv"),
    ]

    verilog_sources = process_f_files(verilog_sources)

    parameters = {}

    parameters['ADDR_W'] = 32
    parameters['AXIL_DATA_W'] = axil_data_w
    parameters['AXIL_STRB_W'] = parameters['AXIL_DATA_W'] // 8
    parameters['APB_DATA_W'] = apb_data_w
    parameters['APB_STRB_W'] = parameters['APB_DATA_W'] // 8
    parameters['AWUSER_EN'] = 0
    parameters['AWUSER_W'] = 1
    parameters['WUSER_EN'] = 0
    parameters['WUSER_W'] = 1
    parameters['BUSER_EN'] = 0
    parameters['BUSER_W'] = 1
    parameters['ARUSER_EN'] = 0
    parameters['ARUSER_W'] = 1
    parameters['RUSER_EN'] = 0
    parameters['RUSER_W'] = 1

    extra_env = {f'PARAM_{k}': str(v) for k, v in parameters.items()}

    sim_build = os.path.join(tests_dir, "sim_build",
        request.node.name.replace('[', '-').replace(']', ''))

    cocotb_test.simulator.run(
        simulator="verilator",
        python_search=[tests_dir],
        verilog_sources=verilog_sources,
        toplevel=toplevel,
        module=module,
        parameters=parameters,
        sim_build=sim_build,
        extra_env=extra_env,
    )
