import unittest
from datetime import date
from garmin_sync.coach_plan_links import component_sports, has_multiple_components, result_confirmed
from garmin_sync.coach_weekly_assessment import compare_day, DayPlanSelection


class Stage2bWorkerTests(unittest.TestCase):
    def test_components_and_legacy_sport_fallback(self):
        session={'sport':'multisport','components':[{'sport':'cycling'},{'sport':'running'}]}
        self.assertEqual(component_sports(session),('cycling','running'))
        self.assertTrue(has_multiple_components(session))
        self.assertEqual(component_sports({'sport':'running'}),('running',))
        self.assertTrue(result_confirmed({'status':'substituted','activity_ids':['a']}))
        self.assertFalse(result_confirmed({'status':'planned','activity_ids':['a']}))

    def test_incomplete_brick_is_not_inferred_complete(self):
        day=date(2026,12,2)
        selection=DayPlanSelection(day,'p','available',())
        session={'id':'s','date':'2026-12-02','sport':'multisport','status':'planned',
                 'components':[{'sport':'cycling'},{'sport':'running'}],'activity_ids':['a']}
        activity={'id':'a','date':'2026-12-02','sport':'cycling'}
        result=compare_day(day,selection,[session],[activity],{})
        self.assertEqual(result[0].status,'insufficient_data')
        self.assertEqual(result[0].link_status,'pending_result')
        self.assertIn('multicomponent_session_manual_result',result[0].limitations)
        session['status']='partially_completed'
        result=compare_day(day,selection,[session],[activity],{})
        self.assertEqual(result[0].status,'insufficient_data')
        self.assertEqual(result[0].link_status,'confirmed')
        self.assertIn('explicit_result:partially_completed',result[0].limitations)
