from core import batch


def test_collects_results_counts_and_sorts_by_video_id():
    def worker(video_id):
        if video_id == 'boom':
            raise RuntimeError('secret detail')
        return {'video_id': video_id, 'success': video_id != 'bad', 'message': 'ok'}

    results, ok, failed = batch.run_video_batch(['c', 'bad', 'a', 'boom', 'b'], worker, max_workers=3)

    assert (ok, failed) == (3, 2)
    assert [r['video_id'] for r in results] == ['a', 'b', 'bad', 'boom', 'c']
    boom = next(r for r in results if r['video_id'] == 'boom')
    assert boom == {'video_id': 'boom', 'success': False, 'message': 'Thread execution error', 'status_code': 500}


def test_video_id_of_names_the_failed_item():
    def worker(item):
        raise ValueError('x')

    results, ok, failed = batch.run_video_batch([{'video_id': 'v1'}], worker, max_workers=10,
                                                video_id_of=lambda item: item['video_id'])
    assert (ok, failed) == (0, 1)
    assert results[0]['video_id'] == 'v1'


def test_empty_input_returns_empty_results():
    assert batch.run_video_batch([], lambda item: None, max_workers=5) == ([], 0, 0)
