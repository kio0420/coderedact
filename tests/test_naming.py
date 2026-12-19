from coderedact.naming import normalize, split_words


def words(s):
    return [s[a:b] for a, b in split_words(s)]


def test_camel_snake_kebab():
    assert words("nsfwImage") == ["nsfw", "Image"]
    assert words("showBananaGallery") == ["show", "Banana", "Gallery"]
    assert words("HTMLParser") == ["HTML", "Parser"]
    assert words("snake_case-and-kebab") == ["snake", "case", "and", "kebab"]
    assert words("banana2go") == ["banana", "2", "go"]


def test_cjk_is_not_a_word_char():
    assert words("香蕉banana") == ["banana"]


def test_normalize_fullwidth_and_case():
    assert normalize("ｂａｎａｎａ") == "banana"
    assert normalize("BaNaNa") == "banana"


def test_offset():
    assert split_words("a b", offset=10) == [(10, 11), (12, 13)]
