"""A deal made while HubSpot refused the company link (the Dec 30 booking test) is linked to the company
once the contact's company link finally works (relay 033)."""

from test_booking import AT
from test_workflow import Harness


def test_a_deal_made_before_the_company_link_is_linked_when_it_works(session_factory):
    h = Harness(session_factory)
    real = h.crm.link_company
    refusing = {"on": True}

    def link_company(contact_hs_id, company):
        if refusing["on"]:
            raise RuntimeError("HubSpot 403 on POST /crm/objects/2026-09/companies/search")
        return real(contact_hs_id, company)

    h.crm.link_company = link_company
    cid = h.started()
    h.approve(cid)
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    (deal,) = h.crm.deals
    assert h.crm.deal_companies == {}  # no company yet
    refusing["on"] = False  # Rasheed adds the permission; the retrying job finishes
    h.advance(hours=2)
    assert h.crm.deal_companies == {deal["id"]: h.crm.companies["Northlake"]}


def test_a_deal_made_after_the_link_is_not_linked_twice(session_factory):
    h = Harness(session_factory)
    cid = h.started()
    h.run()
    h.approve(cid)
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    h.advance(hours=2)
    assert h.crm.deal_links == 0  # made with its company already


def test_a_link_that_lands_while_the_deal_is_made_still_reaches_the_deal(session_factory):
    from bdr.models import Company

    h = Harness(session_factory)
    real = h.crm.link_company
    h.crm.link_company = lambda *a: (_ for _ in ()).throw(RuntimeError("HubSpot 403"))
    cid = h.started()
    h.approve(cid)
    make = h.crm.create_deal_and_meeting

    def deal_while_linked(contact, company, *a, **kw):
        with h.sf.begin() as s:  # the retried upsert finishes at this very moment
            s.get(Company, company.id).hubspot_id = real("hs-x", company)
        return make(contact, company, *a, **kw)

    h.crm.create_deal_and_meeting = deal_while_linked
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    (deal,) = h.crm.deals
    assert h.crm.deal_companies == {deal["id"]: h.crm.companies["Northlake"]}
