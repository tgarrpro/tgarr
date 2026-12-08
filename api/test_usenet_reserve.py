"""The own Usenet reading leaves a quarter of the day's headers for the shared index."""
import ast
from pathlib import Path
tree = ast.parse(Path(__file__).with_name('main.py').read_text(encoding='utf8'))
func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_usenet_index_reserve')
ns = {}
exec(compile(ast.Module(body=[func], type_ignores=[]), 'api_main.py', 'exec'), ns)
reserve = ns['_usenet_index_reserve']
on = {'index': 1, 'per_day': 2_000_000}
assert reserve(on, 0, 3) == 500_000                      # nothing read for the shared index yet
assert reserve(on, 120_000, 3) == 380_000                # what it has read comes off the reserve
assert reserve(on, 900_000, 3) == 0                      # it has had more than its quarter
assert reserve(on, 0, 20) == 0 and reserve(on, 0, 23) == 0   # late in the day the rest goes back
assert reserve({'index': 0, 'per_day': 2_000_000}, 0, 3) == 0  # shared index switched off: no reserve
assert reserve({'index': 1}, 0, 3) == 0
print('test_usenet_reserve: passed')
