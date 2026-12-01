from helao.core.models.run_use import RunUse


def test_anneal_values():
    assert RunUse("postpost_anneal") is RunUse.postpost_anneal
    assert RunUse.pre_anneal.value == "pre_anneal"
    assert RunUse.post_anneal.value == "post_anneal"
