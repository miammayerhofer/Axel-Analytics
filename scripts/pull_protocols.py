import os
import re
import time
import logging
import requests
from datetime import datetime
from selenium import webdriver
from urllib3.util.retry import Retry
from requests.adapters import HTTPAdapter
from selenium.webdriver.common.by import By
from openpyxl import Workbook, load_workbook
from urllib.parse import urljoin, urlparse, unquote
from selenium.webdriver.chrome.options import Options
from openpyxl.styles import Font, PatternFill, Alignment


# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

BASE_FOLDER = "data"
START_YEAR = 2011
END_YEAR = datetime.now().year

LOG_FILE = "Download_Log.xlsx"
PAGE_WAIT_SECONDS = 3
REQUEST_TIMEOUT_SECONDS = 30

COMPETITION_NAME_MAPPING = {
    "gpusa": "Skate America",
    "gpcan": "Skate Canada",
    "gpchn": "Cup of China",
    "gpfra": "Grand Prix de France",
    "gpfin": "Finlandia Trophy",
    "gpjpn": "NHK Trophy",
    "gprus": "Rostelecom Cup",
    "gpita": "Gran Premio d'Italia", # only in 2021
    "gpgbr": "MK John Wilson Trophy", # only in 2022
    "gpf": "Grand Prix Final",
    "fc": "Four Continents",
    "ec": "European Championships",
    "wc": "World Championships",
}

# Competition selection:
# None = run all competitions
# ["wc"] = run only World Championships
# ["gpcan", "gpusa"] = run only Skate Canada and Skate America
COMPETITIONS_TO_RUN = ["gprus"]

# File type selection:
# None = download all file types
# ["Event Protocol"] = download only Event Protocols
# ["Men SP", "Men FS"] = download only Men's programs
# ["Women SP", "Women FS"] = download only Women's programs

FILE_TYPES_TO_DOWNLOAD = None

FILENAME_MAPPING = {
    "Men SP": "Men SP.pdf",
    "Men FS": "Men FS.pdf",
    "Women SP": "Women SP.pdf",
    "Women FS": "Women FS.pdf",
    "Pairs SP": "Pairs SP.pdf",
    "Pairs FS": "Pairs FS.pdf",
    "Dance RD": "Dance RD.pdf",
    "Dance FD": "Dance FD.pdf",
    "Event Protocol": "Event Protocol.pdf",
}

# The script considers these nine categories when reporting completeness.
# Some events/seasons may not publish every category; "Partial" therefore
# means at least one of these files is unavailable, not necessarily an error.


# ---------------------------------------------------------------------------
# LOGGING AND HTTP SESSION
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def create_http_session():
    """Create a requests session with retries for transient server errors."""
    session = requests.Session()

    retry_strategy = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )

    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    })

    return session


# ---------------------------------------------------------------------------
# URL AND FOLDER HELPERS
# ---------------------------------------------------------------------------

def generate_url(year, competition):
    """Generate list of possible ISU results URLs."""
    url_list = []
    season = (f"{year % 100:02d}{(year + 1) % 100:02d}")
    if competition == "wc" or competition == "ec" or competition == "fc":
        url_list.append(f"https://www.isuresults.com/results/season{season}/{competition}{year+1}/index.htm")
        url_list.append(f"https://www.isuresults.com/results/{competition}{year+1}/")
        url_list.append(f"https://www.isuresults.com/results/{competition}{year+1}/index.htm")
    else:
        url_list.append(f"https://www.isuresults.com/results/{competition}{str(year)[-2:]}/")
        url_list.append(f"https://www.isuresults.com/results/{competition}{year}/")
        url_list.append(f"https://www.isuresults.com/results/{competition}{year}/index.htm")
        url_list.append(f"https://results.isu.org/results/season{season}/{competition}{year}/")
        url_list.append(f"https://results.isu.org/results/season{season}/{competition}{year}/index.htm")
        if competition == "gpfin":
            url_list.append(f"https://www.figureskatingresults.fi/results/{season}/CSFIN{year}/index.htm")
    return url_list

def get_season_folder(year):
    return f"{year % 100:02d}-{(year + 1) % 100:02d} Season"

def get_competition_folder(year, competition_name):
    return os.path.join(BASE_FOLDER, get_season_folder(year), competition_name)

# ---------------------------------------------------------------------------
# PDF CLASSIFICATION
# ---------------------------------------------------------------------------

def normalize_text(value):
    """Normalize filenames and page text for consistent matching."""
    value = unquote(str(value or "")).lower()
    value = re.sub(r"[_\-]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def classify_discipline(text):
    """Return Men, Women, Pairs, or Dance when identifiable."""
    # Check Dance before Men/Women/Pairs to avoid incidental text matches.
    if re.search(r"\bice\s*dance\b|\bicedance\b|\bdance\b", text):
        return "Dance"
    if re.search(r"\bmen\b", text):
        return "Men"
    if re.search(r"\b(ladies|women)\b", text):
        return "Women"
    if re.search(r"\bpairs\b", text):
        return "Pairs"
    return None


def classify_segment(text, discipline=None):
    """Return SP, FS, RD, or FD when identifiable."""
    if re.search(r"\bfree\s*dance\b|\b(fd)\b", text):
        return "FD"
    if re.search(r"\brhythm\s*dance\b|\bshort\s*dance\b|\b(rd|sd)\b", text):
        return "RD"

    if re.search(r"\bshort\s*program\b|\b(sp)\b", text):
        return "SP"
    if re.search(r"\bfree\s*skating\b|\bfree\s*skate\b|\b(fs)\b", text):
        return "FS"

    return None


def identify_pdf(link_text, filename, context=""):
    """
    Identify a PDF category.

    Filename has the highest priority, followed by the hyperlink text.
    Table-row context is consulted only if the filename/link text do not
    provide enough information. This reduces accidental classification
    based on neighboring rows.
    """
    filename_text = normalize_text(urlparse(str(filename)).path or filename)
    link_text = normalize_text(link_text)
    context_text = normalize_text(context)

    # Protocol files are not discipline/segment score sheets.
    if "protocol" in filename_text or "protocol" in link_text:
        return "Event Protocol"

    primary_text = f"{filename_text} {link_text}".strip()

    discipline = classify_discipline(primary_text)
    segment = classify_segment(primary_text, discipline)

    # Use row context only for missing pieces, not to override a clear
    # filename or link-text classification.
    if (discipline is None or segment is None) and context_text:
        context_discipline = classify_discipline(context_text)
        context_segment = classify_segment(context_text, discipline)

        if discipline is None:
            discipline = context_discipline
        if segment is None:
            segment = context_segment

    if not discipline or not segment:
        return None

    category = f"{discipline} {segment}"
    return category if category in FILENAME_MAPPING else None


# ---------------------------------------------------------------------------
# FALLBACK FILENAMES
# ---------------------------------------------------------------------------

def get_fallback_filenames(competition, year):
    """
    Candidate legacy/modern filenames.

    These are attempted only for categories not successfully obtained from
    the actual results-page links.
    """
    prefix1 = f"{competition}{str(year)[-2:]}"
    prefix2 = f"{competition}{str(year)}"

    return {
        "Men SP": [
            f"{prefix1}_Men_SP_Scores.pdf",
            f"{prefix1}_Men_SP_Scores.pdf?",
            f"{prefix2}_Men_SP_Scores.pdf",
            f"{prefix2}_Men_SP_Scores.pdf?"
            ],
        "Men FS": [
            f"{prefix1}_Men_FS_Scores.pdf",
            f"{prefix1}_Men_FS_Scores.pdf?",
            f"{prefix2}_Men_FS_Scores.pdf",
            f"{prefix2}_Men_FS_Scores.pdf?"
            ],
        "Women SP": [
            f"{prefix1}_Ladies_SP_Scores.pdf",
            f"{prefix1}_Women_SP_Scores.pdf",
            f"{prefix1}_Ladies_SP_Scores.pdf?",
            f"{prefix1}_Women_SP_Scores.pdf?",
            f"{prefix2}_Ladies_SP_Scores.pdf",
            f"{prefix2}_Women_SP_Scores.pdf",
            f"{prefix2}_Ladies_SP_Scores.pdf?",
            f"{prefix2}_Women_SP_Scores.pdf?",
        ],
        "Women FS": [
            f"{prefix1}_Ladies_FS_Scores.pdf",
            f"{prefix1}_Women_FS_Scores.pdf",
            f"{prefix1}_Ladies_FS_Scores.pdf?",
            f"{prefix1}_Women_FS_Scores.pdf?",
            f"{prefix2}_Ladies_FS_Scores.pdf",
            f"{prefix2}_Women_FS_Scores.pdf",
            f"{prefix2}_Ladies_FS_Scores.pdf?",
            f"{prefix2}_Women_FS_Scores.pdf?",
        ],
        "Pairs SP": [
            f"{prefix1}_Pairs_SP_Scores.pdf",
            f"{prefix1}_Pairs_SP_Scores.pdf?",
            f"{prefix2}_Pairs_SP_Scores.pdf",
            f"{prefix2}_Pairs_SP_Scores.pdf?",
            ],
        "Pairs FS": [
            f"{prefix1}_Pairs_FS_Scores.pdf",
            f"{prefix1}_Pairs_FS_Scores.pdf?",
            f"{prefix2}_Pairs_FS_Scores.pdf",
            f"{prefix2}_Pairs_FS_Scores.pdf?",
            ],
        "Dance RD": [
            f"{prefix1}_IceDance_RD_Scores.pdf",
            f"{prefix1}_IceDance_SD_Scores.pdf",
            f"{prefix1}_Dance_RD_Scores.pdf",
            f"{prefix1}_Dance_SD_Scores.pdf",
            f"{prefix1}_IceDance_RD_Scores.pdf?",
            f"{prefix1}_IceDance_SD_Scores.pdf?",
            f"{prefix1}_Dance_RD_Scores.pdf?",
            f"{prefix1}_Dance_SD_Scores.pdf?",
            f"{prefix2}_IceDance_RD_Scores.pdf",
            f"{prefix2}_IceDance_SD_Scores.pdf",
            f"{prefix2}_Dance_RD_Scores.pdf",
            f"{prefix2}_Dance_SD_Scores.pdf",
            f"{prefix2}_IceDance_RD_Scores.pdf?",
            f"{prefix2}_IceDance_SD_Scores.pdf?",
            f"{prefix2}_Dance_RD_Scores.pdf?",
            f"{prefix2}_Dance_SD_Scores.pdf?",
        ],
        "Dance FD": [
            f"{prefix1}_IceDance_FD_Scores.pdf",
            f"{prefix1}_Dance_FD_Scores.pdf",
            f"{prefix1}_IceDance_FD_Scores.pdf?",
            f"{prefix1}_Dance_FD_Scores.pdf?",
            f"{prefix2}_IceDance_FD_Scores.pdf",
            f"{prefix2}_Dance_FD_Scores.pdf",
            f"{prefix2}_IceDance_FD_Scores.pdf?",
            f"{prefix2}_Dance_FD_Scores.pdf?",
        ],
        "Event Protocol": [
            f"{prefix1}_protocol.pdf?",
            f"{prefix1}_Protocol.pdf?",
            f"{prefix2}_protocol.pdf?",
            f"{prefix2}_Protocol.pdf?",
            "protocol.pdf?",
            f"{prefix1}_protocol.pdf",
            f"{prefix1}_Protocol.pdf",
            f"{prefix2}_protocol.pdf",
            f"{prefix2}_Protocol.pdf",
            "protocol.pdf",
        ],
    }


# ---------------------------------------------------------------------------
# COMPETITION METADATA
# ---------------------------------------------------------------------------

def extract_competition_metadata(driver):
    metadata = {"Date Range": "", "Arena": "", "Location": "",}

    date_pattern = (
        r"\d{1,2}/\d{1,2}/\d{4}\s*[-–]\s*"
        r"\d{1,2}/\d{1,2}/\d{4}"
    )

    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text

        date_match = re.search(date_pattern, body_text)
        if date_match:
            metadata["Date Range"] = date_match.group(0)

        rows = driver.find_elements(By.XPATH, "//tr")
        for row in rows:
            cells = [cell.text.strip() for cell in row.find_elements(By.XPATH, "./td") if cell.text.strip()]

            if len(cells) >= 2 and "/" in cells[0]:
                metadata["Location"] = cells[0]
                metadata["Arena"] = cells[1]
                break

        if not metadata["Location"]:
            lines = [line.strip() for line in body_text.splitlines() if line.strip()]

            for index, line in enumerate(lines):
                if ("/" in line and index + 1 < len(lines) and "arena" in lines[index + 1].lower()):
                    metadata["Location"] = line
                    metadata["Arena"] = lines[index + 1]
                    break

    except Exception as exc:
        logging.warning("Metadata extraction error: %s", exc)

    return metadata


# ---------------------------------------------------------------------------
# RESULTS-PAGE SCRAPING
# ---------------------------------------------------------------------------

def get_pdf_links(driver, page_url):
    """
    Load a results page and return plain dictionaries, not WebElements.

    Extracting href/text/context before navigating away prevents Selenium
    stale-element errors when both page URL formats are checked.
    """
    try:
        driver.get(page_url)
        time.sleep(PAGE_WAIT_SECONDS)

        page_title = driver.title or ""
        body_text = ""

        try:
            body_text = driver.find_element(By.TAG_NAME, "body").text
        except Exception:
            pass

        links_data = []

        for link in driver.find_elements(By.CSS_SELECTOR, "a[href]"):
            href = link.get_attribute("href")
            if not href:
                continue

            path = urlparse(href).path.lower()
            if ".pdf" not in path:
                continue

            link_text = link.text or ""
            context = ""

            try:
                row = link.find_element(By.XPATH, "./ancestor::tr[1]")
                context = row.text or ""

                previous_rows = row.find_elements(By.XPATH, "preceding-sibling::tr[position()<=3]")
                previous_text = " ".join(previous_row.text for previous_row in previous_rows)
                context = f"{context} {previous_text}".strip()
            except Exception:
                pass

            links_data.append({
                "url": urljoin(page_url, href),
                "link_text": link_text,
                "context": context,
                "filename": os.path.basename(urlparse(href).path),
                "page_url": page_url,
            })

        metadata = extract_competition_metadata(driver)

        return {"page_url": page_url, "title": page_title, "body_text": body_text, "links": links_data, "metadata": metadata, "loaded": True}

    except Exception as exc:
        logging.warning("Could not load %s: %s", page_url, exc)
        return {
            "page_url": page_url,
            "title": "",
            "body_text": "",
            "links": [],
            "metadata": {"Date Range": "", "Arena": "", "Location": ""},
            "loaded": False,
        }


# ---------------------------------------------------------------------------
# PDF DOWNLOAD AND VALIDATION
# ---------------------------------------------------------------------------

def is_valid_pdf(filepath):
    """Check the PDF signature rather than trusting file size alone."""
    try:
        if not os.path.isfile(filepath) or os.path.getsize(filepath) == 0:
            return False

        with open(filepath, "rb") as file:
            return file.read(5) == b"%PDF-"
    except OSError:
        return False


def download_pdf(session, pdf_url, filepath, referer=""):
    """
    Download and validate a PDF.

    Existing files are reused only if their PDF signature is valid.
    Invalid/partial existing files are removed before retrying.
    """
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)

    if is_valid_pdf(filepath):
        logging.info("Already exists: %s", filepath)
        return True

    if os.path.exists(filepath):
        logging.warning("Removing invalid existing file: %s", filepath)
        try:
            os.remove(filepath)
        except OSError as exc:
            logging.error("Could not remove invalid file %s: %s", filepath, exc)
            return False

    headers = {"Referer": referer or pdf_url}

    try:
        response = session.get(pdf_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)

        if response.status_code == 404:
            logging.warning("PDF not found (404): %s", pdf_url)
            return False

        response.raise_for_status()

        if not response.content.startswith(b"%PDF-"):
            logging.warning("Response was not a valid PDF: %s", pdf_url)
            return False

        temporary_path = filepath + ".part"
        with open(temporary_path, "wb") as file:
            file.write(response.content)

        # Validate the written file before replacing the destination.
        if not is_valid_pdf(temporary_path):
            os.remove(temporary_path)
            logging.warning("Downloaded file failed PDF validation: %s", pdf_url)
            return False

        os.replace(temporary_path, filepath)
        logging.info("Downloaded: %s", filepath)
        return True

    except requests.RequestException as exc:
        logging.warning("Download failed: %s | %s", pdf_url, exc)
        return False
    except OSError as exc:
        logging.error("File write failed for %s: %s", filepath, exc)
        return False


# ---------------------------------------------------------------------------
# DOWNLOAD ONE COMPETITION
# ---------------------------------------------------------------------------

def download_competition_pdfs(driver, session, year, competition, competition_name):
    competition_folder = get_competition_folder(year, competition_name)
    os.makedirs(competition_folder, exist_ok=True)

    page_urls = generate_url(year, competition)

    if competition_name == "World Championships" or competition_name == "Four Continents" or competition_name == "European Championships":
        year += 1

    logging.info("\nChecking %s (%s)", competition_name, year)

    # Always inspect both page formats. Store only plain data so links from
    # the first page remain usable after Selenium navigates to the second.
    page_results = []
    all_links_by_url = {}

    for page_url in page_urls:
        logging.info("Checking results page: %s", page_url)
        page_result = get_pdf_links(driver, page_url)
        page_results.append(page_result)

        for link_data in page_result["links"]:
            all_links_by_url[link_data["url"]] = link_data

    # Prefer metadata from the first page that contains meaningful metadata.
    metadata = {"Date Range": "", "Arena": "", "Location": ""}
    for page_result in page_results:
        candidate_metadata = page_result["metadata"]
        if any(candidate_metadata.values()):
            metadata = candidate_metadata
            break

    downloaded_categories = set()
    failed_categories = set()

    # First pass: use actual links found on either results page.
    for link_data in all_links_by_url.values():
        category = identify_pdf(link_data["link_text"], link_data["filename"], link_data["context"])

        if not category:
            logging.info("Unclassified PDF link: %s | link text: %r", link_data["url"], link_data["link_text"])
            continue

        if category in downloaded_categories:
            continue

        filepath = os.path.join(competition_folder, FILENAME_MAPPING[category])

        if download_pdf(session, link_data["url"], filepath, referer=link_data["page_url"]):
            downloaded_categories.add(category)
            failed_categories.discard(category)
        else:
            failed_categories.add(category)

    # Reconcile existing valid PDFs. This also supports rerunning the script
    # without redownloading files that were successfully downloaded earlier.
    # Determine which file types to download
    if FILE_TYPES_TO_DOWNLOAD is None:
        file_types_to_process = FILENAME_MAPPING
    else:
        file_types_to_process = {category: filename for category, filename in FILENAME_MAPPING.items() if category in FILE_TYPES_TO_DOWNLOAD}

    for category, filename in file_types_to_process.items():
        filepath = os.path.join(competition_folder, filename)
        if is_valid_pdf(filepath):
            downloaded_categories.add(category)

    # Second pass: construct URLs only for categories still missing.
    fallback_files = get_fallback_filenames(competition, year)

    for category, possible_filenames in fallback_files.items():
        if category not in file_types_to_process:
            continue

        filepath = os.path.join(competition_folder, FILENAME_MAPPING[category])
        found = False

        # Try candidate names against both page roots. This handles the
        # different modern and legacy directory structures.
        for page_url in page_urls:
            for candidate in possible_filenames:
                base_url = page_url.rsplit("/", 1)[0] if page_url.endswith("index.htm") else page_url.rstrip("/")
                candidate_url = f"{base_url}/{candidate.lstrip('/')}"
                logging.info("Trying fallback for %s: %s", category, candidate_url,)

                if download_pdf(session, candidate_url, filepath, referer=page_url):
                    downloaded_categories.add(category)
                    failed_categories.discard(category)
                    found = True
                    break

            if found:
                break

    # Final validation and status.
    # Determine which file types to download
    if FILE_TYPES_TO_DOWNLOAD is None:
        file_types_to_process = FILENAME_MAPPING
    else:
        file_types_to_process = {category: filename for category, filename in FILENAME_MAPPING.items() if category in FILE_TYPES_TO_DOWNLOAD}

    for category, filename in file_types_to_process.items():
        filepath = os.path.join(competition_folder, filename)
        if is_valid_pdf(filepath):
            downloaded_categories.add(category)

    missing_categories = set(FILENAME_MAPPING) - downloaded_categories

    if not missing_categories:
        status = "Complete"
    elif downloaded_categories:
        status = "Partial"
    else:
        status = "None"

    logging.info(
        "%s (%s): %d/%d categories downloaded; status=%s",
        competition_name,
        year,
        len(downloaded_categories),
        len(FILENAME_MAPPING),
        status,
    )

    if missing_categories:
        logging.info("Missing categories for %s (%s): %s", competition_name, year, ", ".join(sorted(missing_categories)))

    result = {
        "Status": status,
        "Downloaded": sorted(downloaded_categories),
        "Missing": sorted(missing_categories),
        "Downloaded Count": len(downloaded_categories),
        "Expected Count": len(FILENAME_MAPPING),
    }

    # Preserve the original boolean return convention: True means at least
    # one category is available, not that all nine categories are complete.
    return bool(downloaded_categories), metadata, result


# ---------------------------------------------------------------------------
# EXCEL LOG
# ---------------------------------------------------------------------------

def generate_excel_log(download_log, years):
    # Load existing workbook or create a new one.
    if os.path.exists(LOG_FILE):
        wb = load_workbook(LOG_FILE)

        if "Competition Log" in wb.sheetnames:
            ws = wb["Competition Log"]
        else:
            ws = wb.active
            ws.title = "Competition Log"

    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Competition Log"

    headers = [
        "Competition", "Season", "Status", "Downloaded Count",
        "Expected Count", "Downloaded Categories", "Missing Categories",
        "Date Range", "Arena", "Location"
    ]

    # Add headers only if the worksheet is empty.
    if ws.max_row == 1 and ws.cell(1, 1).value is None:
        ws.append(headers)

    # Identify the exact competition-season combinations being updated.
    combinations_to_update = set(download_log.keys())

    # Remove only existing rows for those combinations.
    for row in range(ws.max_row, 1, -1):
        competition = ws.cell(row=row, column=1).value
        season = ws.cell(row=row, column=2).value

        if (competition, season) in combinations_to_update:
            ws.delete_rows(row, 1)

    # Append the updated results.
    for (competition_name, season), data in download_log.items():
        ws.append([
            competition_name,
            season,
            data.get("Status", "Not processed"),
            data.get("Downloaded Count", 0),
            data.get("Expected Count", len(FILENAME_MAPPING)),
            ", ".join(data.get("Downloaded", [])),
            ", ".join(data.get("Missing", [])),
            data.get("Date Range", ""),
            data.get("Arena", ""),
            data.get("Location", ""),
        ])

    # Formatting
    header_fill = PatternFill(
        start_color="4472C4",
        end_color="4472C4",
        fill_type="solid"
    )

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="left", vertical="center")

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    widths = {
        "A": 25, "B": 18, "C": 16, "D": 18, "E": 16,
        "F": 55, "G": 55, "H": 25, "I": 30, "J": 30
    }

    for column, width in widths.items():
        ws.column_dimensions[column].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.row_dimensions[1].height = 30

    wb.save(LOG_FILE)
    logging.info("Excel log saved to %s", LOG_FILE)


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    if END_YEAR < START_YEAR:
        raise ValueError("END_YEAR must be greater than or equal to START_YEAR.")

    years = list(range(START_YEAR, END_YEAR + 1))
    download_log = {}

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--user-agent=Mozilla/5.0")

    driver = None
    session = create_http_session()

    try:
        driver = webdriver.Chrome(options=options)
        # Determine which competitions to process
        if COMPETITIONS_TO_RUN is None:
            competitions_to_process = COMPETITION_NAME_MAPPING
        else:
            competitions_to_process = {code: COMPETITION_NAME_MAPPING[code] for code in COMPETITIONS_TO_RUN if code in COMPETITION_NAME_MAPPING}

        for year in years:
            season = get_season_folder(year)

            for competition, competition_name in competitions_to_process.items():
                try:
                    has_downloads, metadata, result = download_competition_pdfs(driver, session, year, competition, competition_name)

                    download_log[(competition_name, season)] = {
                        **result,
                        "Date Range": metadata.get("Date Range", ""),
                        "Arena": metadata.get("Arena", ""),
                        "Location": metadata.get("Location", ""),
                    }

                except Exception:
                    logging.exception("Unexpected error processing %s (%s)", competition_name, year)
                    download_log[(competition_name, season)] = {
                        "Status": "Error",
                        "Downloaded": [],
                        "Missing": list(FILENAME_MAPPING),
                        "Downloaded Count": 0,
                        "Expected Count": len(FILENAME_MAPPING),
                        "Date Range": "",
                        "Arena": "",
                        "Location": "",
                    }

    except Exception:
        logging.exception("Scraper startup/runtime error")

    finally:
        if driver is not None:
            driver.quit()
        session.close()
        # Always write the log, even if part of the scrape failed.
        generate_excel_log(download_log, years)

if __name__ == "__main__":
    main()