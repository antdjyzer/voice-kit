import tempfile
import unittest
from pathlib import Path
from fast_tools.core import Store
from fast_tools.providers import HomeAssistant, HomeEvents, CommandSource, ChildSources

class ProviderTests(unittest.TestCase):
    def test_home_allowlist(self):
        provider=HomeAssistant('http://example',lambda:'unused',['light.office'],request=lambda *a:[{'entity_id':'light.office','state':'off'},{'entity_id':'lock.private','state':'locked'}])
        self.assertEqual(list(provider.home()['data']['entities']),['light.office'])
    def test_weather_units_amounts_and_sun_date(self):
        def request(path,payload=None):
            if 'get_forecasts' in path:return {'service_response':{'weather.home':{'forecast':[{'datetime':'2026-11-21T12:00:00Z','temperature':8,'precipitation':.4}]}}}
            if 'sun.sun' in path:return {'attributes':{'next_rising':'2026-11-22T07:30:00Z','next_setting':'2026-11-21T16:00:00Z'}}
            return {'attributes':{'temperature_unit':'°C','precipitation_unit':'mm'}}
        provider=HomeAssistant('http://example',lambda:'unused',weather_entity='weather.home',request=request)
        data=provider.weather()['data']['days']['2026-11-21']
        self.assertEqual(data['hourly'][0]['precipitation_mm'],.4)
        self.assertNotIn('rain_probability_pct',data['hourly'][0]);self.assertNotIn('sunrise',data);self.assertIn('sunset',data)
    def test_events_reconcile_disconnect_and_reconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'cache');events=HomeEvents(store,['light.office'])
            events.event({'entity_id':'light.office','state':'on'})
            events.snapshot([{'entity_id':'light.office','state':'off'}])
            self.assertEqual(store.read('home')['data']['entities']['light.office']['state'],'on')
            events.disconnect();self.assertEqual(store.read('home')['status'],'unavailable')
            events.snapshot([{'entity_id':'light.office','state':'off'}])
            self.assertEqual(store.read('home')['data']['entities']['light.office']['state'],'off')
    def test_command_adapter_no_shell(self):
        import sys
        source=CommandSource([sys.executable,'-c','print(\'{"observed_at":1,"source":"test","data":{}}\')'])
        self.assertEqual(source()['source'],'test')

class ChildSourceTests(unittest.TestCase):
    def test_partial_failure_keeps_original_age_and_scope(self):
        from fast_tools.core import Tools,Policy
        sources={
            'student':lambda:{'observed_at':1000,'source':'Student source','data':{'children':{'student':{'1970-01-01':{'assignments':[]}}}}},
            'guest':lambda:{'observed_at':1400,'source':'Guest source','data':{'children':{'guest':{'1970-01-01':{'assignments':[]}}}}},
        }
        merged=ChildSources(sources)
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'cache',clock=lambda:1400)
            envelope=merged();store.publish('homework',envelope['data'],envelope['observed_at'],envelope['source'])
            tools=Tools(store,Policy(frozenset(['homework']),frozenset(['student','guest'])))
            self.assertEqual(tools.call('homework.get_status',{'child':'student'})['status'],'stale')
            self.assertEqual(tools.call('homework.get_status',{'child':'guest'})['status'],'fresh')
        sources['student']=lambda:1/0
        self.assertEqual(merged()['data']['children']['student']['1970-01-01']['_observed_at'],1000)
    def test_wrong_child_rejected(self):
        source=ChildSources({'student':lambda:{'observed_at':1,'source':'x','data':{'children':{'guest':{}}}}})
        with self.assertRaises(ValueError):source()

if __name__=='__main__':unittest.main()
