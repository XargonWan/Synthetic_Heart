from helpers import make_message
from test_private_work import _seed

async def test_read_only_compact(plugin,broker,settings,enable_all):
    enable_all()
    _seed(broker)
    assert await plugin.refresh_snapshot()
    async def render():
        return (await plugin.get_static_injection(make_message(),{'interface_path':'telegram_bot/555'}))['hermes_workbench']
    full=await render()
    settings['HERMES_WORKBENCH_ADVISORY_ENABLED']=False
    compact=await render()
    for key in ('work_id=', 'feedback=', 'revision=', 'profile=', 'state='):
        assert key not in compact
    assert 'farmfarm-next' in compact and 'synth-heart' in compact and 'notes' in compact
    assert len(compact)<len(full)
    print('advisory vs read-only chars',len(full),len(compact))
