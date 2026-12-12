"""Project-local T4 protection models. This module never starts PF or runs RMS.

Use RelayModel on the imported study copy, passing the physical breaker and
explicit settings from the T2/T3 tables. All current settings are primary A.
The caller controls scenarios, fault calculation, numerical validity and export.
"""
from dataclasses import dataclass
import json
from pathlib import Path
from math import isclose, sqrt


TEMPLATES = {
    'oc': 'F50_F51 Phase overcurrent',
    'vcoc': 'F50V_F51V Voltage restraint overcurrent',
    'directional': 'F67_F50_F51 Phase directional OC',
    'differential': 'F87L Line Differential (magnitude)',
}


def named(parent, identifier, cls, recursive=0):
    item, = parent.GetContents(identifier + '.' + cls, recursive)
    return item


def set_checked(obj, attr, value, rel_tol=1e-6):
    obj.SetAttribute(attr, value)
    observed = obj.GetAttribute(attr)
    if isinstance(value, float):
        matches = isclose(float(observed), value, rel_tol=rel_tol, abs_tol=1e-7)
    else:
        matches = observed == value
    if not matches:
        raise ValueError(f'{obj.GetFullName()}.{attr}: configured {value!r}, read {observed!r}')
    return observed


def set_numeric_range(typ, attr):
    if typ.GetAttribute(attr):
        typ.SetAttribute(attr, '0.001-1000;0.000001')


def differential_probe(relay, element):
    keys = {
        'stage': ('Idiff', 'Idiffr', 'Idiffr2', 'Idiffunrest', 'Idiffunrestr',
                  'Idiffunrestr2', 'Idiffunrestr3', 'Itap', 'Itapr', 'tap1',
                  'Irestrpercent1', 'Irestrpercent2', 'Tset', 'Ipset1', 'Ipset2', 'outserv'),
        'type': ('rIdiff', 'rItap', 'rtap1', 'rIdiffunrest', 'iunitidiff', 'iunitidifunrest',
                 'iunititap', 'Ts', 'imethod', 'islopetype', 'atype', 'rTset', 'rIrestrpercent1',
                 'rIrestrpercent2', 'rIpset1', 'rIpset2', 'iincTs'),
    }
    rows = {}
    for label, obj in (('stage', element), ('type', element.typ_id)):
        rows[label] = {
            name: {'value': obj.GetAttribute(name), 'unit': obj.GetAttributeUnit(name),
                   'description': obj.GetAttributeDescription(name)}
            for name in keys[label] if obj.HasAttribute(name)
        }
    rows['measurements'] = {obj.loc_name: obj.Inom for obj in relay.GetContents('*.RelMeasure', 1)}
    rows['slots'] = {a.loc_name: b.GetFullName() if b else None for a,b in zip(relay.typ_id.pblk, relay.pelm)}
    return rows


def set_differential_threshold(element, secondary_a, inorm_a, *, unrestrained=False):
    sec_attr = 'Idiffunrestr' if unrestrained else 'Idiffr'
    pu_attr = 'Idiffunrest' if unrestrained else 'Idiff'
    tap_attr = 'Idiffunrestr2' if unrestrained else 'Idiffr2'
    norm = element.tap1 if element.typ_id.rtap1 else element.Itapr
    candidates = [(pu_attr, secondary_a / inorm_a), (sec_attr, secondary_a)]
    if norm and norm > 0:
        candidates.append((tap_attr, secondary_a / norm))
    tried = []
    for attr, value in candidates:
        if not element.HasAttribute(attr):
            continue
        try:
            status = element.SetAttribute(attr, value)
            observed = element.GetAttribute(sec_attr)
            tried.append(dict(attr=attr, value=value, status=status, observed=observed))
        except (AttributeError, ValueError, RuntimeError) as exc:
            tried.append(dict(attr=attr, value=value, error=str(exc)))
            continue
        if isclose(float(observed), secondary_a, rel_tol=1e-5, abs_tol=5e-7):
            return tried
    raise ValueError(f'{element.GetFullName()}.{sec_attr}: target {secondary_a!r}, attempts {tried!r}')


@dataclass
class Protection:
    relay: object
    breaker: object
    current: object
    output: object
    ct: object
    vt: object = None
    timer: object = None
    voltage: object = None
    direction: object = None
    differential: bool = False

    def set_delay(self, seconds):
        if self.timer is not None:
            return set_checked(self.timer, 'Tdelay', float(seconds))
        return set_checked(self.current, 'Tset', float(seconds))

    def readback(self):
        record = {
            'relay': self.relay.loc_name,
            'type': self.relay.typ_id.loc_name,
            'breaker': self.breaker.loc_name,
            'tripping_reference': self.output.pBreaker.loc_name if self.output.pBreaker else None,
            'ct': self.ct.cratio,
            'switching_delay_s': self.output.Tbrkopen,
            'operating_delay_s': self.timer.Tdelay if self.timer else self.current.Tset,
            'setting_secondary_a': self.current.Idiffr if self.differential else self.current.Ipsetr,
        }
        record['setting_primary_a'] = record['setting_secondary_a'] * self.ct.ptapset / self.ct.stapset
        if self.voltage is not None:
            record['vt'] = self.vt.cratio
            record['u_low_line_to_line_pu'] = self.voltage.Usetr * sqrt(3) / self.vt.stapset
        if self.direction is not None:
            record['direction_mode'] = self.current.idir
            record['maximum_torque_angle_deg'] = self.direction.mtau
        return record


class RelayModel:
    def __init__(self, app):
        self.app = app
        self.equip = app.GetProjectFolder('equip')
        self.library = app.GetGlobalLibrary()
        for name in ('Prot', 'ProtRelay', 'ProtGeneric'):
            self.library, = self.library.GetContents(name + '.*', 0)
        self.types = {}

    def relay_type(self, kind):
        if kind in self.types:
            return self.types[kind]
        origin = named(self.library, TEMPLATES[kind], 'TypRelay', 1)
        typ = self.equip.AddCopy(origin, 'T4_' + kind)
        if typ is None or typ.typ_id.GetParent() != typ:
            raise RuntimeError('Expected a private copy of the relay type and frame')
        self.types[kind] = typ
        for ioc in typ.GetContents('*.TypIoc', 0):
            set_numeric_range(ioc, 'rIpset')
        if kind == 'vcoc':
            self._voltage_and_current(typ)
        if kind == 'directional':
            for measurement in typ.GetContents('*.TypMeasure', 0):
                measurement.measureVoltage = 1
                measurement.rUnom = '1-440;1'
        if kind == 'differential':
            diff, = typ.GetContents('*.TypBiasidiff', 0)
            set_numeric_range(diff, 'rIdiff')
            set_numeric_range(diff, 'rIdiffunrest')
        return typ

    def _voltage_and_current(self, typ):
        # Validate against the same verified native T4/S7 template wiring. The
        # tI> timer must get UV AND IOC, and UV must be independent of IOC.
        frame = typ.typ_id
        slots = {slot.loc_name: slot for slot in frame.GetContents('*.BlkSlot', 1)}
        timer = slots['tI>']
        uv = slots['U< (I>)']
        timer.sInput = ['wstart,wands']
        incoming = frame.GetContents('*.BlkSig', 1)
        channel, = [sig for sig in incoming if sig.pnodto == timer and sig.inodto == 0]
        channel.pnodfrom = uv
        unused_block, = [sig for sig in incoming if sig.pnodto == uv and sig.inodto == 1]
        unused_block.pnodfrom = frame
        unused_block.iconfrom = 1
        unused_block.inodfrom = 2
        uvtype, = typ.GetContents('*.TypUlim', 0)
        uvtype.puBaseV = 1
        uvtype.rUset = '1-125;0.001'
        for measurement in typ.GetContents('*.TypMeasure', 0):
            measurement.measureVoltage = 1
            measurement.rUnom = '1-440;1'
            if measurement.loc_name == 'Measurement Seq':
                measurement.measureCurrent = 0

    def instrument(self, breaker, ct_primary, require_vt, cubicle=None):
        cubicle = cubicle if cubicle is not None else breaker.bus1
        voltage_kv = float(cubicle.GetParent().uknom)
        volts = round(voltage_kv * 1000)
        switch_type = f'T4_CB_{volts}V'
        rated_voltage = 40.5 if voltage_kv > 20 else 12.
        current_type = f'T4_CT_{ct_primary:g}A_1A'
        voltage_type = f'T4_VT_{volts}V_100V'

        def create_type(name, cls, attrs):
            kind = self.equip.GetContents(name + '.' + cls, 0)
            if kind:
                obj, = kind
                return obj
            obj = self.equip.CreateObject(cls, name)
            if obj is None:
                raise RuntimeError(f'Could not create type {name}.{cls}')
            for field, val in attrs.items():
                set_checked(obj, field, val)
            return obj

        breaker.typ_id = create_type(switch_type, 'TypSwitch', {'t_open': .06, 'Umax': rated_voltage})
        curr = cubicle.GetContents('T4_CT.StaCt', 0)
        if curr:
            ct, = curr
            if not (isclose(ct.ptapset, float(ct_primary), abs_tol=1e-6) and isclose(ct.stapset, 1., abs_tol=1e-6)):
                raise ValueError(f'{cubicle.GetFullName()} already has {ct.cratio}; requested {ct_primary:g}A/1A')
        else:
            ct = cubicle.CreateObject('StaCt', 'T4_CT')
            ct.typ_id = create_type(current_type, 'TypCt', {'primtaps': [float(ct_primary)], 'sectaps': [1.]})
            set_checked(ct, 'ptapset', float(ct_primary))
            set_checked(ct, 'stapset', 1.)
        vt = None
        if require_vt:
            vert = cubicle.GetContents('T4_VT.StaVt', 0)
            if vert:
                vt, = vert
            else:
                vt = cubicle.CreateObject('StaVt', 'T4_VT')
            vt.typ_id = create_type(voltage_type, 'TypVt', {'primtaps': [float(volts)]})
            set_checked(vt, 'ptapset', float(volts))
            set_checked(vt, 'stapset', 100.)
        return ct, vt

    def _create(self, name, kind, breaker, ct, vt=None, remote_ct=None):
        relay = ct.GetParent().CreateObject('ElmRelay', name)
        typ = self.relay_type(kind)
        relay.typ_id = typ
        slot_elements = list(relay.pelm)
        connected = {
            slot.loc_name: (idx, slot_elements[idx]) for idx, slot in enumerate(typ.pblk)
        }
        for slot_name, element in (('Phase Ct', ct), ('Ct', ct), ('Phase Vt', vt), ('Phase Remote Ct', remote_ct)):
            if slot_name in connected and element is not None:
                slot_elements[connected[slot_name][0]] = element
        if remote_ct is not None and 'Phase Remote Ct' not in connected:
            raise ValueError(f'{typ.loc_name} has no identified remote CT slot')
        relay.pelm = slot_elements
        for slot_name, element in (('Phase Ct', ct), ('Ct', ct), ('Phase Vt', vt), ('Phase Remote Ct', remote_ct)):
            if slot_name in connected and element is not None and relay.GetSlot(slot_name, 0) != element:
                raise RuntimeError(f'{relay.loc_name}.{slot_name} did not bind to {element.loc_name}')
        logic, = relay.GetContents('*.RelLogdip', 1) if kind == 'differential' else relay.GetContents('Output Logic.RelLogdip', 1)
        if logic.pBreaker != breaker:
            logic.pSwitch = [breaker]
        if not isclose(logic.Tbrkopen, .06, abs_tol=1e-6):
            raise RuntimeError(f'{relay.loc_name} failed to read 60 ms from {breaker.loc_name}')
        blocks = {child.loc_name: child for child in relay.GetContents('*', 1)}
        for node in relay.GetContents('*.RelMeasure', 1):
            if node.HasAttribute('Inom'):
                node.Inom = 1.
            if vt is not None and node.HasAttribute('Unom'):
                node.Unom = vt.stapset
        return relay, logic, blocks

    def overcurrent(self, name, breaker, primary_a, delay_s, *,
                    ct_primary=600., undervoltage_pu=None, direction=None,
                    torque_angle_deg=45., enabled=True, cubicle=None):
        if primary_a <= 0 or delay_s < 0:
            raise ValueError('Use a positive pickup and nonnegative delay')
        if direction not in (None, 1, 2):
            raise ValueError('Use 1 for forward or 2 for reverse on the chosen breaker terminal')
        if direction and undervoltage_pu is not None:
            raise ValueError('A directional VCOC stage requires its own verified frame')
        kind = 'directional' if direction else 'vcoc' if undervoltage_pu is not None else 'oc'
        ct, vt = self.instrument(breaker, ct_primary, kind != 'oc', cubicle)
        relay, logic, blocks = self._create(name, kind, breaker, ct, vt)
        for unused in relay.GetContents('*.RelToc', 1) + relay.GetContents('*.RelIoc', 1):
            unused.outserv = 1
        overcurrent = blocks['I> (50-51)' if undervoltage_pu is not None else 'I>>>']
        overcurrent.outserv = 0
        set_checked(overcurrent, 'Ipsetr', float(primary_a * ct.stapset / ct.ptapset))
        timer = voltage = direction_element = None
        if undervoltage_pu is not None:
            timer, voltage = blocks['tI>'], blocks['U< (I>)']
            set_checked(overcurrent, 'Tset', 0.)
            set_checked(voltage, 'Usetr', float(undervoltage_pu * vt.stapset / sqrt(3)))
        if direction is not None:
            set_checked(overcurrent, 'idir', direction)
            direction_element = blocks['VI angle directional']
            set_checked(direction_element, 'mtau', float(torque_angle_deg))
            direction_element.outserv = 0
            blocks['Pcosphi Qsinphi directional'].outserv = 1
        relay.outserv = int(not enabled)
        protection = Protection(relay, breaker, overcurrent, logic, ct, vt, timer, voltage, direction_element)
        protection.set_delay(delay_s)
        return protection

    def differential(self, name, breaker, remote_breaker, primary_a, delay_s, *,
                     ct_primary=600., local_cubicle=None, remote_cubicle=None,
                     slope_one_pct=None, slope_two_pct=None, unrestrained_a=None,
                     enabled=True):
        if primary_a <= 0 or delay_s < 0:
            raise ValueError('Use a positive differential pickup and nonnegative delay')
        ct, _ = self.instrument(breaker, ct_primary, False, local_cubicle)
        remote_ct, _ = self.instrument(remote_breaker, ct_primary, False, remote_cubicle)
        relay, logic, _ = self._create(name, 'differential', breaker, ct, remote_ct=remote_ct)
        diff, = relay.GetContents('*.RelBiasidiff', 1)
        probe = {'before': differential_probe(relay, diff)}
        rp = Path(__file__).resolve().with_name('relay_diff_' + name + '.json')
        nominal_a = relay.GetSlot('Measurement', 0).Inom
        try:
            probe['release_attempts'] = set_differential_threshold(diff, primary_a * ct.stapset / ct.ptapset, nominal_a)
            for attr, value in [('Irestrpercent1', slope_one_pct), ('Irestrpercent2', slope_two_pct)]:
                if value is not None:
                    set_checked(diff, attr, float(value))
            if unrestrained_a is not None:
                probe['unrestrained_attempts'] = set_differential_threshold(
                    diff, unrestrained_a * ct.stapset / ct.ptapset, nominal_a, unrestrained=True)
        finally:
            probe['after'] = differential_probe(relay, diff)
            rp.write_text(json.dumps(probe, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')
        relay.outserv = int(not enabled)
        result = Protection(relay, breaker, diff, logic, ct, differential=True)
        result.set_delay(delay_s)
        return result


RESULT_ATTRIBUTES = (
    'c:Ttrip', 'c:TripTime', 'c:triptime', 'c:T', 'c:t', 'c:tr', 'c:ts',
    'c:I', 'c:Imax', 'c:Idiff', 'c:Idiffr', 'c:Irest', 'c:I_A', 'c:yout',
    'm:I', 'm:Imax', 'm:Idiff', 'm:Irestr', 'm:ttrip',
)


def fault_readback(protection):
    result = protection.readback()
    result['pf_results'] = {}
    for tag, obj in (('relay', protection.relay), ('stage', protection.current), ('output', protection.output),
                     ('dir', protection.direction), ('uv', protection.voltage), ('timer', protection.timer)):
        if obj is None:
            continue
        vals = {}
        keys = sorted(set(RESULT_ATTRIBUTES) | {name for name in dir(obj) if name.startswith(('c:', 'm:'))})
        for attr in keys:
            if not obj.HasAttribute(attr):
                continue
            try:
                val = obj.GetAttribute(attr)
            except (AttributeError, ValueError, RuntimeError):
                continue
            if isinstance(val, (int, float, str)):
                vals[attr] = {'value': val, 'unit': obj.GetAttributeUnit(attr)}
        result['pf_results'][tag] = vals
    result['starting_unit'] = protection.relay.IsStarted()
    return result


def trace_readback(trace, protections):
    """Read the active Short-Circuit Trace after ExecuteInitialStep or NextStep."""
    started = trace.GetStartedDevices()
    tripped = trace.GetTrippedDevices()
    waiting = trace.GetNonStartedDevices()
    data = {}
    for protection in protections:
        relay = protection.relay
        present = relay in started or relay in tripped
        switches = trace.GetDeviceSwitches(relay) if present else []
        data[relay.loc_name] = {
            'started': relay in started,
            'tripped': relay in tripped,
            'not_started': relay in waiting,
            'device_time_s': trace.GetDeviceTime(relay) if present else None,
            'switches': {switch.loc_name: trace.GetSwitchTime(relay, switch) for switch in switches},
        }
    return data
