"""Canonical title keys. The cases are titles found in the two books processed so far."""

import pytest

from app.knowledge.normalise import (
    ALIAS,
    EXACT,
    Glossary,
    acronym_definitions,
    acronym_key,
    long_form,
    looks_like_acronym,
    title_key,
)


def key(title: str, glossary: Glossary | None = None) -> str:
    return title_key(title, glossary or Glossary({})).key


@pytest.mark.parametrize(
    "titles",
    [
        ["Contrastive methods", "contrastive methods", "Contrastive method"],
        ["Energy-based models (EBMs)", "energy-based models (EBMs)", "energy-based model"],
        ["Hopfield networks", "Hopfield network"],
        ["Audio-Visual CorrelationModeling", "Audio-Visual Correlation Modeling"],  # glued by PDF extraction
        ["The free energy", "free energy"],
        ["The loss function", "loss function"],
        ["Self-driving cars", "self‐driving car", "Self–driving cars"],  # typographic hyphen and dash
        ["Regularization terms", "regularization term"],
        ["joint embedding predictive architectures (JEPAs)", "joint embedding predictive architecture (JEPA)"],
        ["Kullback-Leibler (KL) divergence", "Kullback-Leibler divergence"],
        ["Discovering latent variables", "discovering latent variables."],
    ],
)
def test_titles_that_name_the_same_thing_share_a_key(titles) -> None:
    assert len({key(title) for title in titles}) == 1


@pytest.mark.parametrize(
    "first, second",
    [
        ("Latent variable energy function (marginalization form)", "Latent variable energy function (minimization form)"),
        ("Boltzmann machine", "restricted Boltzmann machine"),
        ("Inference in Hopfield networks", "Hopfield networks"),
        ("Audio-visual generation", "Conditional Audio-Visual Generation"),
        ("Autoencoder", "Denoising autoencoder (AE)"),
    ],
)
def test_different_things_keep_different_keys(first, second) -> None:
    assert key(first) != key(second)


@pytest.mark.parametrize("word", ["analysis", "process", "dynamics", "continuous", "loss", "minima"])
def test_words_that_only_look_plural_are_kept(word) -> None:
    assert key(word) == word


def test_a_leading_article_is_ignored_but_a_lone_article_is_kept() -> None:
    assert key("An autoencoder with a bottleneck") == "autoencoder with a bottleneck"
    assert key("A") == "a"


@pytest.mark.parametrize("token", ["EBM", "EBMs", "H-JEPA", "VICReg", "AEs", "ADAS's", "SSL", "KL", "VQ-VAE", "NLLB-200"])
def test_acronyms_are_recognised(token) -> None:
    assert looks_like_acronym(token)


@pytest.mark.parametrize("token", ["Perception", "fastMRI", "k-means", "energy", "Audio-Visual", "A", "deep learning"])
def test_ordinary_words_are_not_acronyms(token) -> None:
    assert not looks_like_acronym(token)


@pytest.mark.parametrize(
    "acronym, expected", [("H-JEPA", "hjepa"), ("EBMs", "ebm"), ("ADAS's", "adas"), ("ADAS", "adas"), ("VICReg", "vicreg")]
)
def test_acronym_keys_drop_hyphens_case_and_plurals(acronym, expected) -> None:
    assert acronym_key(acronym) == expected


@pytest.mark.parametrize(
    "acronym, preceding, expected",
    [
        ("DL", "deep learning", "deep learning"),
        ("AE", "An autoencoder", "autoencoder"),
        ("VICReg", "variance-invariance-covariance regularization", "variance-invariance-covariance regularization"),
        ("ADAS's", "advanced driver-assistance systems", "advanced driver-assistance systems"),
        ("H-JEPA", "Hierarchical joint embedding predictive architecture", "Hierarchical joint embedding predictive architecture"),
        ("EBMs", "this tutorial is about energy-based models", "energy-based models"),
        ("KL", "Kullback-Leibler", "Kullback-Leibler"),
        ("GPU", "graphics processing unit", "graphics processing unit"),
    ],
)
def test_long_forms_are_found_before_the_acronym(acronym, preceding, expected) -> None:
    assert long_form(acronym, preceding) == expected


@pytest.mark.parametrize("acronym, preceding", [("CNN", "a model"), ("XYZ", "nothing like it here"), ("AE", "")])
def test_no_long_form_is_invented(acronym, preceding) -> None:
    assert long_form(acronym, preceding) is None


def test_definitions_are_collected_from_running_text() -> None:
    text = "We use self-supervised learning (SSL) and a convolutional neural network (CNN), see (Fig. 3)."
    assert acronym_definitions(text) == [("ssl", "self-supervised learning"), ("cnn", "convolutional neural network")]


def test_a_bare_acronym_takes_the_key_of_its_long_form() -> None:
    glossary = Glossary.from_texts(["energy-based models (EBMs)", "Principal component analysis (PCA)"])
    ebm = title_key("EBM", glossary)

    assert ebm.key == key("Energy-based models (EBMs)") and ebm.method == ALIAS and ebm.is_bare_acronym
    assert title_key("PCA", glossary).key == key("principal component analysis")


def test_an_acronym_inside_a_title_is_expanded() -> None:
    glossary = Glossary.from_texts(["An autoencoder (AE) with a bottleneck", "energy-based models (EBMs)"])

    assert key("Masked AEs", glossary) == key("masked autoencoders")
    assert key("Inference in latent variable EBMs", glossary) == key("inference in latent variable energy-based models")


def test_an_unknown_acronym_stays_as_it_is_and_is_reported() -> None:
    result = title_key("AI", Glossary({}))

    assert (result.key, result.method, result.is_bare_acronym) == ("ai", EXACT, True)


def test_an_ambiguous_acronym_is_left_out_of_the_glossary() -> None:
    glossary = Glossary.from_texts(["mean squared error (MSE)", "multi-scale entropy (MSE)", "deep learning (DL)"])

    assert "mse" not in glossary.long_forms
    assert glossary.long_forms["dl"] == "deep learning"


def test_the_more_frequent_long_form_wins() -> None:
    glossary = Glossary.from_texts(["mean squared error (MSE)"] * 2 + ["multi-scale entropy (MSE)"])

    assert glossary.long_forms["mse"] == "mean squared error"
    assert glossary.aliases_of("mean squared error") == ["mse"]


def test_a_title_made_only_of_punctuation_still_gets_a_key() -> None:
    assert key("—") != ""
