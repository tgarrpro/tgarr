"""The API and crawler must not flag ordinary Windows code page labels."""
import ast
from pathlib import Path
import re
import unittest


def pattern(path,name):
    tree=ast.parse(path.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in node.targets):
            return re.compile(ast.literal_eval(node.value.args[0]),re.IGNORECASE)
    raise AssertionError(name+' missing')


class Filters(unittest.TestCase):
    def test_common_codepages_are_not_false_positives(self):
        root=Path(__file__).resolve().parent.parent
        for regex in (pattern(root/'api'/'main.py','CSAM_RX'),pattern(root/'crawler'/'main.py','_CSAM_RX')):
            for text in ('cp1250 charset','cp1251 subtitle','cp1258 file'):
                self.assertIsNone(regex.search(text),text)
            for text in ('child porn','cp123','cp1259'):
                self.assertIsNotNone(regex.search(text),text)


if __name__=='__main__': unittest.main()
