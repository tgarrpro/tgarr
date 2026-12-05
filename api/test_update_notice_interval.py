import ast,re,unittest
from pathlib import Path
source=Path('main.py' if Path('main.py').exists() else 'api_main.py').read_text(encoding='utf8'); tree=ast.parse(source)
nodes=[n for n in tree.body if (isinstance(n,ast.FunctionDef) and n.name in ('_ver_tuple','_update_state')) or (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='UPDATE_STALLED_AFTER_S' for t in n.targets))]
ns={'_VERSION_RX':re.compile(r'^\d{1,4}\.\d{1,4}\.\d{1,4}$'),'TGARR_VERSION':'0.5.19','UPDATE_CHECK_ENABLED':True,'_PINNED_TAG':''}
exec(compile(ast.Module(body=nodes,type_ignores=[]),'api_main.py','exec'),ns)
class Tests(unittest.TestCase):
 def test_updater_gets_time_to_run_at_12_hour_cadence(self):
  rows={'update_latest':'0.5.20','update_seen':'0.5.20|100000'}
  self.assertEqual(ns['_update_state'](rows,100000+13*3600)['kind'],'pending')
  self.assertEqual(ns['_update_state'](rows,100000+24*3600)['kind'],'stalled')
if __name__=='__main__': unittest.main()
