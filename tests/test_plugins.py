import unittest
from plugins.bbh import BBHExactEvaluator
from plugins.humaneval import HumanEvalHarnessEvaluator
from plugins.math_numeric import MathNumericEvaluator

class PluginTests(unittest.TestCase):
    def test_math_final_answer(self):
        result=MathNumericEvaluator().evaluate({"reference_answer":"#### 42"}, "Working... therefore $42.")
        self.assertTrue(result.passed)
    def test_bbh_normalization(self):
        self.assertTrue(BBHExactEvaluator().evaluate({"reference_answer":"Yes"}, " yes\n").passed)
    def test_humaneval_refuses_host_execution(self):
        self.assertIsNone(HumanEvalHarnessEvaluator().evaluate({}, "code").score)
if __name__=="__main__": unittest.main()
