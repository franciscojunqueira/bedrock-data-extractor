"""Smoke tests das novas rotas HTML /schema-train e /schema-refine (Fase 4A)."""

from __future__ import annotations


def test_schema_train_page_renders(app_client):
    r = app_client.get("/schema-train")
    assert r.status_code == 200
    html = r.text
    assert "Treinar Schema" in html
    assert "tr-submit" in html
    assert "Premium" in html
    assert 'task=train' in html


def test_schema_refine_page_renders(app_client):
    r = app_client.get("/schema-refine")
    assert r.status_code == 200
    html = r.text
    assert "Refinar Schema" in html
    assert "rf-submit" in html
    assert 'task=refine' in html


def test_suggest_page_has_tier_toggle(app_client):
    r = app_client.get("/suggest")
    assert r.status_code == 200
    html = r.text
    # Tier toggle adicionado na Fase 4A
    assert 'name="sg-tier"' in html
    assert 'value="standard"' in html
    assert 'value="premium"' in html
    assert "Opus Vision" in html


def test_menu_has_new_items(app_client):
    r = app_client.get("/suggest")
    assert r.status_code == 200
    html = r.text
    assert 'href="/schema-train"' in html
    assert 'href="/schema-refine"' in html
    assert "Treinar Schema" in html
    assert "Refinar Schema" in html
