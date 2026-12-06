"""JSON and a portable Markdown/PNG response report."""
import numpy as np

from robot_learning_workbench.data.native import atomic_json
from robot_learning_workbench.robot.calibration import JOINTS

from .analysis import held_target


def save_report(folder, report, command_t, commands, feedback_t, real, sim):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    fig = Figure(figsize=(13, 13), layout='constrained')
    FigureCanvasAgg(fig)
    panels = fig.subplots(len(JOINTS), 2, sharex=True, squeeze=False)
    fig.suptitle(f"SO-101 response · {report['waveform']} · {report['excited_axis']} · {report['source']}")
    for i, (name, (response, error)) in enumerate(zip(JOINTS, panels)):
        response.step(command_t, commands[:, i], where='post', label='Sent target', color='#8c5e18', alpha=.85)
        response.plot(feedback_t, real[:, i], label='Feedback (P2)', color='#14758c')
        response.plot(feedback_t, sim[:, i], label='MuJoCo', color='#b75050', linestyle='--')
        target = held_target(command_t, commands[:, i], feedback_t)
        error.plot(feedback_t, (real[:, i]-sim[:, i])*1000, label='Feedback − MuJoCo', color='#69489a')
        error.plot(feedback_t, (target-real[:, i])*1000, label='Target − feedback', color='#326b3b', alpha=.7)
        response.set_ylabel(name+'\nrad')
        error.set_ylabel('mrad')
        for ax in (response, error):
            ax.grid(alpha=.25)
    panels[0, 0].legend(loc='best', fontsize=8)
    panels[0, 1].legend(loc='best', fontsize=8)
    for axis in panels[-1]:
        axis.set_xlabel('Log time from first command (s)')
    fig.savefig(folder/'response.png', dpi=130)

    def value(row, field, precision=2):
        x = row.get(field)
        return '—' if x is None else f'{x:.{precision}f}'

    identity = report['identity']
    scene = identity['scene']['revision']
    source = '합성 지연·감쇠 주입 로그' if report['source'] == 'synthetic' else '실물 피드백 로그'
    lines = ['# SO-101 동적 응답 비교', '', f'{source}와 MuJoCo를 비교했습니다. Scene은 `{scene}`이고 '
             f'확정 보정은 `{identity["device_profile_name"]}`입니다.',
             '', f'명령 {report["n_commands"]}개, 피드백 {report["n_feedback"]}개. '
             f'피드백 간격 중앙값 {report["feedback_sample_median_ms"]:.2f} ms. '
             f'물리 틱으로 인한 최대 명령 적용 지연 {report["max_command_tick_delay_ms"]:.2f} ms.',
             '', '![축별 응답 및 오차](response.png)', '',
             '| 축 | 식별 상태 실물 로그 / Sim | 지연 ms | 상승 10–90% ms | 정상상태 오차 rad | 궤적 RMSE rad |',
             '|---|---|---:|---:|---:|---:|']
    for name, item in report['axes'].items():
        a, b = item['real'], item['sim']
        def pair(field, precision=2):
            return f'{value(a, field, precision)} / {value(b, field, precision)}'
        lines.append(f"| {name} | {a['status']} / {b['status']} | {pair('delay_ms')} | "
                     f"{pair('rise_10_90_ms')} | {pair('steady_state_error_rad', 5)} | "
                     f"{item['trajectory_rmse_rad']:.5f} |")
    lines.extend(['', '지연·상승 시간·정상상태 오차 칸은 로그 / MuJoCo 순서입니다. '
                  'RMSE는 원래 피드백 시각에서 계산했습니다.', '', '## 식별 한계 및 Domain Randomization', ''])
    lines.extend('- '+note for note in report['limits_of_identification'])
    for name, item in report['axes'].items():
        if ranges := item['domain_randomization']:
            lag, tau, gain = (ranges[k] for k in ('additional_delay_ms', 'time_constant_delta_ms', 'response_gain_ratio'))
            lines.append(f'- `{name}` 시뮬레이션 탐색 범위는 추가 지연 {lag[0]:.1f}~{lag[1]:.1f} ms, '
                         f'시정수 편차 {tau[0]:.1f}~{tau[1]:.1f} ms, 응답 이득비 {gain[0]:.3f}~{gain[1]:.3f}입니다.')
    if report['source'] == 'synthetic':
        lines.append('- 이 범위는 합성 검증 예시입니다. 실물 반복 측정에서 범위를 다시 산출합니다.')
    lines.extend(['', '선택 로그 필드의 개수와 축별 최대 크기, SHA 및 시뮬레이션 태그는 '
                  '`report.json`에 기록했습니다.', ''])
    (folder/'report.md').write_text('\n'.join(lines), encoding='utf-8')
    atomic_json(folder/'report.json', report)
