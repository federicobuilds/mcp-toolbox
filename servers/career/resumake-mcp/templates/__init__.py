"""Resumake LaTeX resume templates."""

from .template1 import generate as basic
from .template2 import generate as awesome_cv
from .template3 import generate as two_column
from .template4 import generate as deedy
from .template5 import generate as helvetica
from .template6 import generate as minimal
from .template7 import generate as moderncv
from .template8 import generate as mcdowell
from .template9 import generate as colorbox

TEMPLATES = {
    "basic": {
        "generate": basic,
        "engine": "pdflatex",
        "description": "Clean, simple single-column resume using standard LaTeX article class",
        "preview": "Centered name in small caps, horizontal rules under section headings, standard serif font",
    },
    "awesome-cv": {
        "generate": awesome_cv,
        "engine": "xelatex",
        "description": "Modern resume based on Awesome-CV class with accent colors and icons",
        "preview": "Roboto/Source Sans Pro fonts, FontAwesome icons, colored accent bars, compact entries",
    },
    "two-column": {
        "generate": two_column,
        "engine": "pdflatex",
        "description": "Two-column layout with narrow left sidebar for skills",
        "preview": "0.25/0.75 column split, skills in left column, experience in right column, small caps name",
    },
    "deedy": {
        "generate": deedy,
        "engine": "xelatex",
        "description": "Deedy resume with two balanced columns and Raleway font",
        "preview": "Two equal columns, Raleway/Lato fonts, colored section headings, compact layout",
    },
    "helvetica": {
        "generate": helvetica,
        "engine": "xelatex",
        "description": "Classic Helvetica resume using res.cls with margin style",
        "preview": "Left-aligned section labels, indented content blocks, Helvetica font throughout",
    },
    "minimal": {
        "generate": minimal,
        "engine": "xelatex",
        "description": "Elegant minimal resume with Crimson Text and Montserrat fonts",
        "preview": "Golden-ratio spacing, Crimson Text body, Montserrat headings, clean whitespace",
    },
    "moderncv": {
        "generate": moderncv,
        "engine": "pdflatex",
        "description": "ModernCV classic style with blue accent color",
        "preview": "Classic ModernCV layout, blue theme, structured entries with dates on left",
    },
    "mcdowell": {
        "generate": mcdowell,
        "engine": "xelatex",
        "description": "McDowell CV optimized for tech industry resumes",
        "preview": "Times New Roman, compact layout, three-part header, optimized for ATS",
    },
    "colorbox": {
        "generate": colorbox,
        "engine": "pdflatex",
        "description": "Colorful resume with black date badges and modern typography",
        "preview": "Black colorbox date badges with white text, lmodern body, Helvetica headings",
    },
}
