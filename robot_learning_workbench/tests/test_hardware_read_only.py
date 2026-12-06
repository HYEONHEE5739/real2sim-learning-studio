"""Hardware paths must preserve arm Goal/Torque registers, including cleanup."""
import pytest
from test_robot_lifecycle import make
from robot_learning_workbench.robot.devices import DeviceError


@pytest.mark.parametrize('role',['leader','follower'])
def test_read_only_device_connect_feedback_cancel_close_never_writes(tmp_path,role):
    device,sdk,trace=make(tmp_path,role);device.read_only=True
    device.connect();device.read();device.stop()
    if role=='leader':device.activate()  # Source's existing activation must remain passive.
    else:
        with pytest.raises(DeviceError,match='ARM_MOTION_NOT_APPROVED'):device.activate()
    with pytest.raises(DeviceError):device.send(dict.fromkeys(sdk.bus.motors,0.))
    device.close()
    assert not any(t in ('disable','configure','enable','send','write_Goal_Position')for t in trace)
    assert ('disconnect',False) in trace and sdk.bus.torque==1


def test_read_only_connect_failure_preserves_torque(tmp_path):
    device,sdk,trace=make(tmp_path);device.read_only=True;sdk.bus.is_calibrated=False
    with pytest.raises(DeviceError):device.connect()
    assert ('disconnect',False) in trace and 'disable' not in trace


def test_observer_factory_checks_calibration_before_sdk_construction(tmp_path,monkeypatch):
    from robot_learning_workbench.robot.configuration import create_observer
    from test_precision_calibration import bound
    saved,_=bound('follower');p=tmp_path/'wrong.json';p.write_text('{}')
    with pytest.raises(ValueError,match='calibration'):
        create_observer({'role':'follower','calibration_path':str(p),'sdk':{'port':saved['identity']['port'],'id':saved['identity']['id'],'use_degrees':True}},saved)


def test_direct_official_device_cannot_enable_full_arm_motion(tmp_path):
    device,sdk,_=make(tmp_path)
    class OfficialBus(type(sdk.bus)):
        __module__='lerobot.motors.feetech.feetech'
    sdk.bus.__class__=OfficialBus
    from robot_learning_workbench.robot.devices import Follower
    same=Follower(sdk,profile=device.profile,calibration_path=device.calibration_path,identity=device.identity,model_hash=device.profile['urdf_sha256'])
    assert same.read_only is True
    with pytest.raises(DeviceError,match='ARM_MOTION_NOT_APPROVED'):same.activate()


def test_reference_collection_cannot_release_any_arm_joint(tmp_path):
    from robot_learning_workbench.robot.devices import CalibrationDevice
    f,sdk,trace=make(tmp_path);cal=CalibrationDevice(sdk,role='follower',identity=f.identity,calibration_path=f.calibration_path)
    cal.exclusive=True
    for n in ('shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll'):
        with pytest.raises(DeviceError):cal.release(n,approved=True)
    assert 'disable'not in trace


def test_second_observer_cannot_share_an_active_serial_identity(tmp_path):
    port=tmp_path/'shared-memory-follower';one,_,_=make(tmp_path,port=port)
    # Separate file/profile fixture, same canonical serial identity.
    other_dir=tmp_path/'other';other_dir.mkdir();two,_,_=make(other_dir,port=port)
    one.read_only=two.read_only=True
    one.connect()
    try:
        with pytest.raises(DeviceError):two.connect()
    finally:one.close();two.close()


def test_sdk_follower_holds_kernel_exclusivity_on_a_pseudoterminal(tmp_path):
    import errno
    import os
    import pty
    from types import SimpleNamespace
    from robot_learning_workbench.robot.devices import Follower

    master,slave=pty.openpty()
    port=os.ttyname(slave)
    os.close(slave)
    observer=None
    try:
        device,sdk,trace=make(tmp_path,port=port)

        class SerialBus(type(sdk.bus)):
            __module__='lerobot.motors.feetech.fixture'

            def connect(self):
                self.fd=os.open(self.port,os.O_RDWR|os.O_NOCTTY)
                self.is_connected=True

            def close_port(self):
                os.close(self.fd)
                super().close_port()

        sdk.bus.__class__=SerialBus
        sdk.bus.port_handler=SimpleNamespace(ser=SimpleNamespace(fileno=lambda:sdk.bus.fd),
                                              closePort=sdk.bus.close_port)
        observer=Follower(sdk,profile=device.profile,calibration_path=device.calibration_path,
                          identity=device.identity,model_hash=device.profile['urdf_sha256'])
        observer.connect()
        with pytest.raises(OSError) as error:
            peer=os.open(port,os.O_RDWR|os.O_NOCTTY)
            os.close(peer)
        assert error.value.errno==errno.EBUSY
        observer.close()
        os.close(os.open(port,os.O_RDWR|os.O_NOCTTY))
        assert ('disconnect',False) in trace and 'disable' not in trace
    finally:
        if observer is not None:observer.close()
        os.close(master)
