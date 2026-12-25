import unittest
from rtc_grid_matrix import cases,review,rank
from rtc_grid_variants import VARIANTS,options
from test_rtc_grid_audit import sample


def records():
    result=[]
    for slot,name,order,offset in cases(['P4Q68'],'shift'):
        payload = dict(sample(order),variant=name,offset=offset,av='16.1.0',opencv='4.13.0')
        result.append(dict(slot=slot,data=payload,rc=0,stderr=0,gpu=['RTX 4090',0,24000]))
    return result


class MatrixTests(unittest.TestCase):
    def test_strict_stages(self):
        self.assertEqual(len(cases(list(VARIANTS),'scan')),16)
        for stage,keys in [('scan',['P4Q68']),('shift',[]),('confirm',['P4Q68','P4Q68']),
                           ('confirm',['P4Q53','P4Q68']),('scan',['unknown'])]:
            with self.assertRaises(ValueError):
                cases(keys,stage)
        with self.assertRaises(ValueError):
            options('override')
        self.assertEqual(options('P4B53')[1]['bufsize'],'1590k')
        self.assertEqual(options('P5Q62')[1]['multipass'],'qres')

    def test_records(self):
        selected,metrics,frames=review(records(),['P4Q68'],'shift')
        self.assertEqual(selected,['P4Q68'])
        self.assertEqual(len(frames),1000)
        for kind in ('broken','shift','metric','hardware','order'):
            data=records()
            if kind=='broken':
                data[1]['rc']=1
                self.assertEqual(review(data,['P4Q68'],'shift')[0],[])
                continue
            elif kind=='shift':
                data[1]['data']['offset']=0
            elif kind=='metric':
                data[1]['data']['rows'][1]['psnr']-=1
            elif kind=='hardware':
                data[0]['gpu'][1]=26
            else:
                data.reverse()
            with self.subTest(kind=kind),self.assertRaises(ValueError):
                review(data,['P4Q68'],'shift')

    def test_no_ranking_without_both_orders_and_offsets(self):
        _,metrics,_=review(records(),['P4Q68'],'shift')
        with self.assertRaises(ValueError):
            rank(metrics,['P4Q68'])
        rows=metrics+[dict(r,offset=0) for r in metrics]
        self.assertEqual(rank(rows,['P4Q68']),['P4Q68'])
        rows[1]['issues']='250_center'
        with self.assertRaises(ValueError):
            rank(rows,['P4Q68'])
